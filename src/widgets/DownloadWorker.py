"""Downloads files and folders from Telegram into a local folder (runs on a QThreadPool thread).

HOW A FILE IS PUT TOGETHER
  Its parts (file_parts, in part_order) are fetched one at a time into '<random>.enc', decrypted
  (services/CryptoService.py) and appended to a temporary '<random>.part' file, both in the target folder. Only when every part arrived with the size stored in the database AND the SHA-256 of the joined
  file equals the one stored at upload is it renamed to the real name, so a failed, cancelled or corrupted
  download never leaves a file behind.

NAMES ON DISK
  Nothing is overwritten: a file whose name is taken becomes 'name (2).ext'. A folder merges into an existing
  folder of the same name. Characters the operating system does not allow are replaced with '_'.

RETRIES
  A part that fails (network error, Telegram error, incomplete data) is fetched again up to PART_RETRIES times
  (widgets/utils.py retryPart) before the file fails, so a hiccup in the last of 100 parts costs one part, not
  the whole file. Whatever the failed attempt left behind is removed first. A wrong key (CryptoError) is not retried.

CANCEL stops after the current block (also while the checksum is verified). Files that were already completed are kept.
"""
import hashlib
import os
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from time import perf_counter

from PySide6.QtCore import QObject, QRunnable, Signal, Slot

from core.logger import getLogger
from services.CryptoService import CryptoError, decryptStream, encryptedSize, loadOrCreateKey
from services.DatabaseService import DatabaseManager
from services.TelegramManager import TelegramManager, CLOUD_PART_SIZE
from widgets.utils import formatSize, describeError, retryPart

log = getLogger("download")

_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"{p}{n}" for p in ("COM", "LPT") for n in range(1, 10))}


def safeName(name: str, windows: bool = os.name == "nt") -> str:
    """A database name made usable as a local file name."""
    name = name.replace("\0", "_").replace("/", "_")
    if windows:
        name = "".join("_" if c in '<>:"\\|?*' or ord(c) < 32 else c for c in name).rstrip(" .")
        if name.split(".")[0].strip().upper() in _WINDOWS_RESERVED:
            name = "_" + name
    return name if name not in ("", ".", "..") else "_"


def freePath(folder: Path, name: str, isFolder: bool = False) -> Path:
    """folder/name, or the first 'name (n)' that does not exist yet."""
    candidate, n = folder / name, 1
    p = PurePath(name)
    while os.path.lexists(candidate):
        n += 1
        candidate = folder / (f"{name} ({n})" if isFolder else f"{p.stem} ({n}){p.suffix}")
    return candidate


class DownloadCancelled(Exception):
    pass


@dataclass
class DownloadFailure:
    """A file or folder that could not be downloaded; enough to try it again (DownloadWorker(retry=...))."""
    nodeId: int
    name: str
    folder: str             #local folder it was being saved into
    isFolder: bool
    reason: str

    @property
    def label(self) -> str:
        return str(Path(self.folder) / safeName(self.name))


@dataclass
class DownloadResult:
    """Final outcome of one DownloadWorker run."""
    saved: int = 0              #files written to disk
    failed: int = 0             #files/folders that could not be downloaded
    folders: int = 0            #folders created or merged into
    cancelled: bool = False
    error: str | None = None    #set when the worker crashed, or with the reason of the first failure
    failures: list = field(default_factory=list)    #DownloadFailure of every item that failed (empty if the worker crashed)


class DownloadSignals(QObject):
    """Same names as the upload's WorkerSignals, so the progress dialog can treat both alike."""
    scanned : Signal = Signal(int)                          #number of files to download
    fileStarted : Signal = Signal(int, int, str, object)    #number (1-based), total files, name, size in bytes
    fileProgress : Signal = Signal(object, object)          #bytes of this file written, size of this file
    fileWaiting : Signal = Signal(object, object, int, int) #local mode: the server is fetching a part
    fileVerifying : Signal = Signal(object, object)         #bytes checksummed so far, size of this file
    fileDone : Signal = Signal(int, bool)
    committing : Signal = Signal()                          #unused: a download writes nothing to the database
    finished : Signal = Signal(object)                      #DownloadResult; always emitted exactly once


class DownloadWorker(QRunnable):
    PROGRESS_INTERVAL = 0.05    #seconds between progress signals

    def __init__(self, nodeIds: list[int], destination: str, retry: list[DownloadFailure] | None = None):
        """`retry`: failures of an earlier run to try again. Each goes back into the folder it failed in, so a file of a
        downloaded folder lands inside that folder again (`nodeIds` is then ignored)."""
        super().__init__()
        self.retry = retry
        self.nodeIds = nodeIds if retry is None else [f.nodeId for f in retry]     #files and/or folders picked in the explorer
        self.destination = Path(destination)    #folder chosen by the user
        self.signals = DownloadSignals()
        self._cancel = threading.Event()
        self._lastEmit = 0.0
        self._tg: TelegramManager | None = None

    def cancel(self):
        """Thread-safe. Also breaks a request that is waiting for the server."""
        self._cancel.set()
        tg = self._tg
        if tg is not None:
            tg.abort()

    @Slot()
    def run(self):
        result = DownloadResult()
        try:
            #Own connections: sqlite3 connections cannot be shared between threads
            self._process(DatabaseManager(), TelegramManager(), result)
        except Exception as e:
            log.exception("Download aborted by an unexpected error")
            result.failed += 1
            result.error = f"unexpected error ({type(e).__name__})"
        finally:
            log.info("Download finished: %d saved, %d failed%s", result.saved, result.failed,
                     " (cancelled)" if result.cancelled else "")
            self.signals.finished.emit(result)

    def _scan(self, db: DatabaseManager, result: DownloadResult) -> list[tuple[dict, Path]]:
        """Create the local folders (empty ones too) and return [(file node, folder to save it in)]."""
        files: list[tuple[dict, Path]] = []

        #An explicit stack, not a recursive closure: a closure that refers to itself keeps `db` alive until the garbage
        #collector runs on some other thread, and sqlite3 connections must be closed on the thread that made them.
        if self.retry is None:
            stack = [(node, self.destination) for node in reversed(db.topLevelNodes(self.nodeIds))]
        else:
            stack = []
            for f in reversed(self.retry):
                node = db.getNode(f.nodeId)
                if node is None:
                    result.failed += 1
                    result.failures.append(DownloadFailure(f.nodeId, f.name, f.folder, f.isFolder, "no longer in the index"))
                    continue
                stack.append((node, Path(f.folder)))
        while stack and not self._cancel.is_set():
            node, folder = stack.pop()
            if not node["is_directory"]:
                files.append((node, folder))
                continue
            #The root has no name: downloading it puts its contents straight into the destination
            if node["id"] != DatabaseManager.ROOT_ID:
                name = safeName(node["name"])
                target = folder / name
                if os.path.lexists(target) and not target.is_dir():     #a file is in the way
                    target = freePath(folder, name, isFolder=True)
                try:
                    target.mkdir(exist_ok=True)
                except OSError as e:
                    log.warning("Could not create folder %s (%s)", target, type(e).__name__)
                    result.failed += 1
                    result.error = result.error or f"could not create folder '{name}'"
                    result.failures.append(DownloadFailure(node["id"], node["name"], str(folder), True,
                                                           f"could not create the folder ({describeError(e)})"))
                    continue
                result.folders += 1
                folder = target
            stack.extend((child, folder) for child in reversed(db.listChildren(node["id"])))
        return files

    def _process(self, db: DatabaseManager, tg: TelegramManager, result: DownloadResult):
        self._tg = tg
        files = self._scan(db, result)
        folderFailures = result.failed
        total = len(files) + folderFailures
        self.signals.scanned.emit(total)
        for number in range(1, folderFailures + 1):
            self.signals.fileDone.emit(number, False)
        log.info("Downloading %d file(s) into %s", len(files), self.destination)

        for number, (node, folder) in enumerate(files, folderFailures + 1):
            if self._cancel.is_set():
                break
            try:
                saved = self._downloadOne(db, tg, node, folder, number, total)
            except Exception as e:
                if self._cancel.is_set():
                    break
                log.exception("[%d/%d] Download FAILED for %s", number, total, node["name"])
                result.failed += 1
                reason = describeError(e)
                result.error = result.error or f"{node['name']}: {reason}"
                result.failures.append(DownloadFailure(node["id"], node["name"], str(folder), False, reason))
                self.signals.fileDone.emit(number, False)
                continue
            log.info("[%d/%d] Saved %s", number, total, saved)
            result.saved += 1
            self.signals.fileDone.emit(number, True)
        result.cancelled = self._cancel.is_set()

    def _report(self, done: int, total: int, force: bool = False):
        now = perf_counter()
        if force or now - self._lastEmit >= self.PROGRESS_INTERVAL:
            self._lastEmit = now
            self.signals.fileProgress.emit(done, total)

    def _verify(self, path: Path, expected: str, total: int):
        """Read the finished file back and compare its SHA-256 with the one taken at upload."""
        digest = hashlib.sha256()
        done = 0
        self.signals.fileVerifying.emit(done, total)
        with open(path, "rb") as f:
            while block := f.read(1024 * 1024):
                if self._cancel.is_set():
                    raise DownloadCancelled()
                digest.update(block)
                done += len(block)
                now = perf_counter()
                if now - self._lastEmit >= self.PROGRESS_INTERVAL:
                    self._lastEmit = now
                    self.signals.fileVerifying.emit(done, total)
        if digest.hexdigest() != expected:
            raise RuntimeError("checksum mismatch: the downloaded data is corrupted")

    def _downloadOne(self, db: DatabaseManager, tg: TelegramManager, node: dict, folder: Path,
                     number: int, fileCount: int) -> Path:
        parts = db.getParts(node["id"])                 #ordered by part_order
        total = node["size_bytes"]
        if [p.order for p in parts] != list(range(1, len(parts) + 1)) or sum(p.size for p in parts) != total:
            raise RuntimeError("the database is missing parts of this file")
        if not tg.isLocal and any(encryptedSize(p.size) > CLOUD_PART_SIZE for p in parts):
            raise RuntimeError("it has parts over 20 MB: switch on local mode to download it")
        log.info("[%d/%d] %s: %s in %d part(s)", number, fileCount, node["name"], formatSize(total), len(parts))
        self.signals.fileStarted.emit(number, fileCount, node["name"], total)

        key = loadOrCreateKey()
        name = uuid.uuid4().hex
        temp = folder / f"{name}.part"
        encrypted = folder / f"{name}.enc"          #the part being fetched, as stored on Telegram
        done = 0            #bytes of the file in the parts that are decrypted
        received = 0        #bytes of the current part
        partSize = 0

        def checkCancel(_n: int = 0):
            if self._cancel.is_set():
                raise DownloadCancelled()

        def onBytes(n: int):
            nonlocal received
            checkCancel()
            received += n
            self._report(done + min(received, partSize), total)

        try:
            temp.touch(exist_ok=False)
            for part in parts:
                checkCancel()

                def fetchPart():
                    nonlocal received, partSize
                    #Undo what an earlier failed attempt left: downloadPart APPENDS to `encrypted`, and a part
                    #may have been decrypted halfway into `temp`.
                    encrypted.unlink(missing_ok=True)
                    if temp.stat().st_size != done:
                        with open(temp, "r+b") as f:
                            f.truncate(done)
                    if tg.isLocal:                      #no progress while the server fetches the part
                        self.signals.fileWaiting.emit(done, total, part.order, len(parts))
                    received, partSize = 0, part.size
                    got = tg.downloadPart(part.tgFileId, encrypted, onBytes)
                    if got != encryptedSize(part.size):
                        raise RuntimeError(f"part {part.order} is incomplete ({got} of {encryptedSize(part.size)} bytes)")
                    with open(encrypted, "rb") as source, open(temp, "ab") as out:
                        decryptStream(source, out, key, checkCancel)
                        written = out.tell()
                    encrypted.unlink()
                    if written != done + part.size:
                        raise RuntimeError(f"part {part.order} does not have the expected size")

                retryPart(fetchPart, f"[{number}/{fileCount}] {node['name']}: part {part.order}/{len(parts)}",
                          log, self._cancel, DownloadCancelled, giveUpOn=(CryptoError,))
                done += part.size
                self._report(done, total, force=True)
            self._verify(temp, node["sha256"], total)
            final = freePath(folder, safeName(node["name"]))
            temp.rename(final)
            return final
        finally:
            temp.unlink(missing_ok=True)                #no-op after a successful rename
            encrypted.unlink(missing_ok=True)
