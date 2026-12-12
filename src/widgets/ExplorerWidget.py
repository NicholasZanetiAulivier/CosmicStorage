"""Screen 2 (res/ui/explorer.ui): the file explorer.

OVERVIEW
  ExplorerWidget  wraps the loaded QWidget (a plain Python object, not a QWidget subclass).
                  Child widgets are found by Designer objectName: upButton, refreshButton,
                  newFolderButton, downloadButton, plusButton, exportButton, importButton, pathEdit, searchEdit, table.
  EventFilter     makes the page (and the table) accept files dragged in from the OS file manager.
  CallbackFilter  event filter that hands events to a method (used for the table's own row drag & drop).
  UploadWorker    QRunnable that uploads files to Telegram on a pool thread.
  WorkerSignals   Qt signal holder so the worker can report progress to the GUI thread.
  UploadResult    what the worker reports when it ends (stored / failed / discarded / cancelled / error).
  (widgets/UploadProgressDialog.py shows the progress and owns the Cancel button.)
  Downloads live in widgets/DownloadWorker.py and widgets/DownloadProgressDialog.py.

UPLOAD FLOW  ("+" button or drag & drop)
  onFilesUpload(paths) -> ignored while an upload is running (self.busy); otherwise the progress
    dialog opens (modal) and UploadWorker(paths, currentParent) starts on self.threadPool
    folders are opened up first (UploadWorker._scan), then for each file: stream one part (<= ~200 MB local, 20 MB cloud) -> TelegramManager.sendDocumentPart -> collect FilePart
                   (progress signals feed the dialog's two bars; Cancel aborts the stream)
                   every part is encrypted while it is read (services/CryptoService.py)
                   the file's SHA-256 is computed from the very bytes being sent (no second read)
    after ALL files are on Telegram: DatabaseManager.addTree() stores folders and files in ONE transaction.
    If the user cancels, nothing is written, not even the files that were already uploaded.
    when the worker ends it emits `finished` -> the dialog shows the summary -> loadFileList() refreshes the table;
    when the user closes the dialog, uploading is allowed again

NAVIGATION
  Rows show a folder or file icon (and "Folder" in the Type column). Double-click (or Enter on) a folder opens it;
  the "up" button / Alt+Up goes to the parent and is disabled at the root. The path box above the table always shows
  the folder being viewed ('/Photos/2024'). Opening a folder clears the search box.
  Uploads (+ button, drag & drop) always go into the folder being viewed; the progress dialog names it.

PATH BOX: it is editable. Type a path and press Enter to jump there: '/Photos/2024' (absolute), 'Photos' (relative to the
  folder being viewed), '..' (up); '/' and '\\' both work and names are case-insensitive. A path that does not exist, or that
  points at a file, shows a message and the box returns to the current path. Escape also restores it.

MOVE (drag & drop inside the table): drag one or more selected rows onto a FOLDER row to move them there. The folder
  under the cursor is highlighted; dropping anywhere else does nothing. Rules (DatabaseManager.moveNodes):
    * a file whose name already exists in the destination gets ' (2)', ' (3)' ... like an upload;
    * a folder merges into a folder of the same name; if a FILE has that name the folder gets ' (2)';
    * a folder cannot be moved into itself or one of its own subfolders (blocked);
    * an item already inside the destination is left alone.
  Items are judged one by one: the allowed ones move, the blocked ones stay, and one message lists what was not moved and why.
  Qt's built-in item drag is switched off (NoDragDrop; it would clear the source cells on a "move"); the drag is started
  here with a QDrag carrying the node ids as JSON in the custom mime type RowDragMime. Files dragged in from the OS
  still upload (EventFilter), also when dropped on the table.

CUT / COPY / PASTE (Ctrl+X / Ctrl+C / Ctrl+V or right-click; works on a multi-selection): Paste goes into the folder
  being viewed, "Paste into folder" into the right-clicked one. Cut + paste follows the MOVE rules; copy + paste is the
  same but duplicates (nothing is re-uploaded). The clipboard is the app's own, not the system's.

RENAME: select a row, then F2 or right-click -> "Rename" edits the Name cell in place (Enter saves, Esc or clicking away
  with no change cancels). The same name rules as for new folders apply; a clash with another entry in that folder
  (case-insensitive) is refused with a message. Only the name changes: contents and Telegram parts are untouched.

NEW FOLDER  (current folder): the toolbar button, Ctrl+Shift+N, or right-click in the table -> "New folder".
  Names are checked (not empty, no / or \\, not '.'/'..', not already used in that folder, case-insensitive).

STATE: self.currentParent is the id of the directory being shown (DatabaseManager.ROOT_ID = '/').
The toolbar's "Start Up" button (backButton) sends Signals.GO_TO_START_UP; Application then shows the
start-up screen again. It is disabled while an upload runs.

GOOGLE DRIVE (toolbar "Drive", optional): widgets/DriveController.py may replace the file list while the explorer is idle
(not busy, not renaming, no dialog), then calls reloadAfterSync().

On quit (Application.aboutToQuit) backupDatabase() uploads an encrypted copy of the database to the chat, if
Telegram was connected.

EXPORT / IMPORT (toolbar): database, settings and encryption key as one file (widgets/BackupDialogs.py). After an
import the app goes back to the start-up screen with the imported settings.

DELETE (Del or right-click, multi-selection): a dialog lists everything that will go, then the index entries are
removed. The messages stay in the Telegram chat.

FAILED FILES: when an upload or download ends with errors, its dialog grows a list of the files that failed (path and
  reason) and a "Retry failed (n)" button. The workers collect them in UploadResult.failures / DownloadResult.failures
  (UploadFailure / DownloadFailure). Retry starts a new worker with only those items (UploadWorker(retry=...),
  DownloadWorker(retry=...)); each goes back into the folder it failed in, and what fails again is listed again.

SORTING: click a column header to sort by it (ascending), click it again for descending. The arrow in the header shows
  the current order. sortRows() orders the rows before the table is filled; folders stay above files in both directions
  (not in search results), equal values fall back to the name, and "file2" sorts before "file10". The order is kept while
  navigating, searching and refreshing, and the selection survives a re-sort.

DOWNLOAD (double-click or Enter on a file, right-click, or the toolbar's down arrow; multi-selection): asks for a
  local folder, then DownloadWorker joins each file's parts in order. Folders download with everything inside;
  double-clicking a folder still opens it.
"""
from PySide6.QtWidgets import (QWidget, QLineEdit, QPushButton, QLabel, QFileDialog, QTableWidgetItem, QTableWidget, QAbstractItemView,
                               QInputDialog, QMessageBox, QMenu, QStyle, QApplication,
                               QDialog, QDialogButtonBox, QTreeWidget, QTreeWidgetItem, QVBoxLayout)
import hashlib
import sqlite3
from PySide6.QtCore import Qt, Slot, QRunnable, QThreadPool, QObject, QEvent, Signal, QTimer
from PySide6.QtGui import QPalette, QIcon, QDragEnterEvent, QDragMoveEvent, QDragLeaveEvent, QDropEvent, QKeySequence, QShortcut, QDrag, QBrush
from PySide6.QtCore import QMimeData, QPoint, QItemSelectionModel, QStandardPaths
import json
import os
import re
from core.signals import Signals
from core.logger import getLogger
from core.config import localModeEnabled
from widgets.utils import toResPath, formatSize, formatTimestamp, describeError, retryPart
from functools import partial
from contextlib import contextmanager
from services.DatabaseService import DatabaseManager, FilePart, MoveBlocked
from services.TelegramManager import TelegramManager
from services.BotApiServer import BotApiServer, BotApiError, BotApiCancelled
from services.BackupService import encryptedDatabaseBackup
from services.CryptoService import EncryptingReader, encryptedSize, plainCapacity, loadOrCreateKey
from widgets.BackupDialogs import exportDialog, importDialog
from widgets.UploadProgressDialog import UploadProgressDialog
from widgets.DownloadProgressDialog import DownloadProgressDialog
from widgets.DownloadWorker import DownloadWorker
from widgets.BusyDialog import runBusy, isBusyActive, setBusyMessage, busyCancelEvent
from time import sleep, perf_counter
from math import ceil
from dataclasses import dataclass, field
import threading

from pathlib import Path
import mimetypes

log = getLogger("explorer")
uploadLog = getLogger("upload")     #separate topic so upload progress is easy to spot in the terminal

class EventFilter(QObject):
    """Accepts drag & drop of files from outside the app onto the page.

    Installed on the page widget (QUiLoader forms cannot be subclassed, so an event filter is used).
    Any drag carrying URLs is accepted; on drop the local file paths are passed to `onFiles`.
    The table must NOT accept drops itself (see ExplorerWidget.__init__), or it swallows the events.
    """

    def __init__(self, onFiles, parent=None):
        super().__init__(parent)
        self.onFiles = onFiles      #callback(list[str])

    def eventFilter(self, obj, event: QEvent):
        t = event.type()
        if t in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
            if event.mimeData().hasUrls():
                event.acceptProposedAction()
                return True
        elif t == QEvent.Type.Drop:
            event : QDropEvent = event
            md = event.mimeData()
            if md.hasUrls():
                files = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
                log.info("Drag & drop received: %d item(s)", len(files))
                event.acceptProposedAction()
                self.onFiles(files)
                return True
        return False


class CallbackFilter(QObject):
    """Event filter that calls `callback(obj, event) -> bool` (True = event handled and consumed)."""

    def __init__(self, callback, parent=None):
        super().__init__(parent)
        self.callback = callback

    def eventFilter(self, obj, event: QEvent):
        return self.callback(obj, event)


#Table columns, in the order loadFileList() fills them. Used by the sorting below.
COL_NAME, COL_SIZE, COL_TYPE, COL_DATE, COL_LOCATION = range(5)


def _naturalKey(text: str) -> list:
    """'file10' sorts after 'file2' (digit runs compare as numbers, the rest case-insensitively)."""
    return [(0, int(part), "") if part.isdigit() else (1, 0, part.casefold()) for part in re.split(r"(\d+)", text or "")]


def _sortKey(column: int):
    """Key function for one table column. Dates are UTC ISO 8601 strings, which already sort chronologically."""
    if column == COL_SIZE:
        return lambda r: r["size_bytes"] or 0
    if column == COL_TYPE:
        return lambda r: _naturalKey("Folder" if r["is_directory"] else (r["mime_type"] or "File"))
    if column == COL_DATE:
        return lambda r: r["created_at"] or ""
    if column == COL_LOCATION:
        return lambda r: _naturalKey(r.get("location", ""))
    return lambda r: _naturalKey(r["name"])


def sortRows(rows: list[dict], column: int, descending: bool, foldersFirst: bool = True) -> list[dict]:
    """Rows ordered by a table column.

    Equal values always fall back to the name (ascending), whichever way the column is ordered. With `foldersFirst`
    (the directory listing) folders stay above files in BOTH directions, like a file manager; search results are mixed.
    """
    def order(group: list[dict]) -> list[dict]:
        group = sorted(group, key=_sortKey(COL_NAME))                           #tie-break, kept by the stable sorts below
        return sorted(group, key=_sortKey(column), reverse=descending)

    if not foldersFirst:
        return order(rows)
    return order([r for r in rows if r["is_directory"]]) + order([r for r in rows if not r["is_directory"]])


RowDragMime = "application/x-cosmicstorage-nodes"     #JSON list of node ids being dragged inside the explorer table


class UploadCancelled(Exception):
    """Raised inside the upload stream when the user pressed Cancel (not an OSError on purpose,
    so `requests`/urllib3 let it through instead of wrapping it)."""


class _HashingReader:
    """Passes read() on to an open file and feeds everything that was read into `digest`, so the checksum
    covers exactly the bytes that were encrypted and sent.

    mark() / rewind() let a part that failed to upload be read (and hashed) again from its start."""

    def __init__(self, fp, digest):
        self._fp = fp
        self._digest = digest
        self._mark = (fp.tell(), digest.copy())

    def read(self, n: int = -1) -> bytes:
        data = self._fp.read(n)
        self._digest.update(data)
        return data

    def mark(self):
        """Remember the current file position and checksum state: the start of a part."""
        self._mark = (self._fp.tell(), self._digest.copy())

    def rewind(self):
        """Go back to the last mark(): the file position and the checksum are restored."""
        position, digest = self._mark
        self._fp.seek(position)
        self._digest = digest.copy()

    def hexdigest(self) -> str:
        return self._digest.hexdigest()


@dataclass
class UploadFailure:
    """A file or folder that could not be uploaded; enough to try it again (UploadWorker(retry=...))."""
    path: str               #local path
    folder: tuple           #key of the explorer folder it belongs in (see UploadWorker._scan); for a folder, its own key
    isFolder: bool
    reason: str

    @property
    def label(self) -> str:
        return self.path


@dataclass
class UploadResult:
    """Final outcome of one UploadWorker run."""
    stored: int = 0             #files written to the database
    failed: int = 0             #files/folders that could not be read or uploaded
    folders: int = 0            #uploaded folders now in the database (new or merged)
    discarded: int = 0          #files fully uploaded but dropped because the batch was cancelled
    cancelled: bool = False
    error: str | None = None    #set when the database write failed or the worker crashed
    failures: list = field(default_factory=list)    #UploadFailure of every item that failed


class WorkerSignals(QObject):
    """QRunnable is not a QObject, so the worker's Qt signals live on this helper object.

    Sizes are `object` (Python int) on purpose: Qt's int is 32 bit and files can be larger than 2 GB.
    """
    fileStarted : Signal = Signal(int, int, str, object)    #number (1-based), total files, name, size in bytes
    fileProgress : Signal = Signal(object, object)          #bytes of this file that Telegram/the network really took, size of this file
    fileWaiting : Signal = Signal(object, object, int, int) #local mode: a part is with the Bot API server (confirmed bytes, size, part, partCount)
    fileDone : Signal = Signal(int, bool)                   #number, uploaded OK?
    scanned : Signal = Signal(int)                          #number of files found once dropped folders were opened
    committing : Signal = Signal()                          #all files are on Telegram, writing to the database now
    finished : Signal = Signal(object)                      #UploadResult; always emitted exactly once


class UploadWorker(QRunnable):
    """Uploads files to Telegram and registers them in the database. Runs on a QThreadPool thread.

    Parts are <= TelegramManager.maxPartSize bytes: ~200 MB with the local Bot API server, 20 MB in cloud mode.
    A folder is uploaded with everything in it (see _scan); the same folder tree is created in the database,
    merging with folders that already exist.
    Links to folders inside it are not followed. If one file fails the error is
    logged and the remaining files are still attempted.

    The database is only touched AFTER every file is on Telegram, in one transaction. So cancel()
    (callable from the GUI thread) leaves no trace in the database. Parts that were already sent
    stay on Telegram as unreferenced messages, same as for a failed upload.
    Always emits signals.finished(UploadResult) at the end, even on failure.
    """

    PROGRESS_INTERVAL = 0.05    #seconds: progress signals are throttled, the stream reads in ~8 KB blocks

    def __init__(self, files: list[str], parentId: int, retry: list[UploadFailure] | None = None):
        """`retry`: failures of an earlier run to try again into the same `parentId`; they keep their folder, so a file
        of an uploaded folder goes back into that folder (`files` is then ignored)."""
        super().__init__()
        self.retry = retry
        self.files = files if retry is None else [f.path for f in retry]    #absolute local paths
        self.parentId = parentId    #id of the destination directory in `nodes`
        self.signals = WorkerSignals()
        self._cancel = threading.Event()
        self._lastEmit = 0.0
        self._tg: TelegramManager | None = None     #the connection owner of this run (for cancel)

    def cancel(self):
        """Ask the worker to stop as soon as possible (thread-safe). Also breaks a request that is
        waiting for the Bot API server, so cancelling does not have to wait for Telegram."""
        self._cancel.set()
        tg = self._tg
        if tg is not None:
            tg.abort()

    @Slot()
    def run(self):
        started = perf_counter()
        result = UploadResult()
        try:
            #Own connections: sqlite3 connections cannot be shared between threads
            db : DatabaseManager = DatabaseManager()
            tg : TelegramManager = TelegramManager()
            self._process(db, tg, result)
        except Exception as e:
            uploadLog.exception("Upload aborted by an unexpected error")
            result.stored, result.discarded = 0, 0
            result.failed = len(self.files)
            result.error = f"unexpected error ({type(e).__name__})"
            result.failures = ([UploadFailure(f.path, f.folder, f.isFolder, result.error) for f in self.retry] if self.retry is not None
                               else [UploadFailure(f, (), Path(f).is_dir(), result.error) for f in self.files])
        finally:
            db = tg = None
            uploadLog.info("Upload finished in %.1fs: %d stored, %d failed, %d discarded%s", perf_counter() - started,
                           result.stored, result.failed, result.discarded, " (cancelled)" if result.cancelled else "")
            self.signals.finished.emit(result)

    def _process(self, db: DatabaseManager, tg: TelegramManager, result: UploadResult):
        self._tg = tg
        destination = db.getPath(self.parentId)
        uploadLog.info("Upload started: %d item(s) -> %s", len(self.files), destination)

        folders, files, unreadable = self._scan(self.files) if self.retry is None else self._scanRetry(self.retry)
        total = len(files) + len(unreadable)
        self.signals.scanned.emit(total)
        for number, failure in enumerate(unreadable, 1):
            result.failed += 1
            result.failures.append(failure)
            self.signals.fileDone.emit(number, False)

        #(folder it goes into, name, mime, sha256, parts) of files that are on Telegram
        pending: list[tuple[tuple, str, str | None, str, list[FilePart]]] = []
        pendingPaths: list[Path] = []       #local file of each `pending` entry, for the failure list
        for number, (folder, path) in enumerate(files, len(unreadable) + 1):
            if self._cancel.is_set():
                break
            if not path.is_file():
                uploadLog.warning("[%d/%d] Skipped %s: not a regular file", number, total, path.name)
                result.failed += 1
                result.failures.append(UploadFailure(str(path), folder, False, "not a regular file"))
                self.signals.fileDone.emit(number, False)
                continue
            try:
                sha256, parts = self._uploadOne(tg, path, number, total)
            except Exception as e:
                if self._cancel.is_set():       #includes UploadCancelled and errors caused by the aborted stream
                    break
                #Parts already sent stay on Telegram but nothing is written to the database
                uploadLog.exception("[%d/%d] Upload FAILED for %s", number, total, path.name)
                result.failed += 1
                result.failures.append(UploadFailure(str(path), folder, False, describeError(e)))
                self.signals.fileDone.emit(number, False)
                continue
            pending.append((folder, path.name, mimetypes.guess_type(path.name)[0], sha256, parts))
            pendingPaths.append(path)
            self.signals.fileDone.emit(number, True)

        if self._cancel.is_set():
            result.cancelled = True
            result.discarded = len(pending)
            uploadLog.info("Upload cancelled: %d uploaded file(s) discarded, nothing written to the database", len(pending))
            return

        if pending or folders:
            self.signals.committing.emit()
            try:
                ids = db.addTree(self.parentId, folders, pending)
                result.stored, result.folders = len(ids), len(folders)
                uploadLog.info("Stored %d file(s) and %d folder(s) in %s", len(ids), len(folders), destination)
            except Exception as e:
                uploadLog.exception("Writing the uploaded files to the database FAILED")
                result.failed += len(pending)
                result.error = f"could not save to the database ({type(e).__name__})"
                result.failures += [UploadFailure(str(p), entry[0], False, result.error) for p, entry in zip(pendingPaths, pending)]

    def _scan(self, paths: list[str]) -> tuple[list[tuple], list[tuple[tuple, Path]], list[UploadFailure]]:
        """Open up the dropped folders. Returns (folders, files, unreadable).

        A folder is a tuple of keys leading to it from the destination, e.g. ((0, "Photos"), "2024"); parents come
        before children. The number in the first key keeps two dropped folders with the same name apart.
        `files` is a list of (folder, local path), where folder () is the destination itself.
        `unreadable` lists the folders that could not be listed, as failures.
        """
        folders: list[tuple] = []
        files: list[tuple[tuple, Path]] = []
        unreadable: list[UploadFailure] = []
        for index, entry in enumerate(paths):
            top = Path(entry)
            if not top.is_dir():
                files.append(((), top))
                continue
            self._walk(top, ((index, top.name or "Folder"),), folders, files, unreadable)
        return folders, files, unreadable

    def _scanRetry(self, items: list[UploadFailure]) -> tuple[list[tuple], list[tuple[tuple, Path]], list[UploadFailure]]:
        """Like _scan, for the failures of an earlier run: each keeps the folder key it had, so it ends up in the same
        folder. Folders that already exist are merged into, so only the failed items are added."""
        folders: dict[tuple, None] = {}         #ordered set: parents before children
        files: list[tuple[tuple, Path]] = []
        unreadable: list[UploadFailure] = []

        def addWithParents(key: tuple):
            for i in range(1, len(key) + 1):
                folders.setdefault(key[:i])

        for item in items:
            if item.isFolder:
                found: list[tuple] = []
                self._walk(Path(item.path), item.folder, found, files, unreadable)
                for key in found:
                    addWithParents(key)
            else:
                addWithParents(item.folder)
                files.append((item.folder, Path(item.path)))
        return list(folders), files, unreadable

    def _walk(self, top: Path, topKey: tuple, folders: list[tuple], files: list[tuple[tuple, Path]], unreadable: list[UploadFailure]):
        """Add the folder `top` (explorer key `topKey`) and everything in it to `folders` / `files`."""
        def onError(e: OSError):
            where = Path(e.filename or top)
            try:
                key = topKey + where.relative_to(top).parts
            except ValueError:
                key = topKey
            unreadable.append(UploadFailure(str(where), key, True, describeError(e)))
            uploadLog.warning("Could not read folder %s (%s)", where.name, type(e).__name__)

        for current, subfolders, names in os.walk(top, onerror=onError):     #does not follow links to folders
            if self._cancel.is_set():
                break
            here = Path(current)
            key = topKey + here.relative_to(top).parts
            folders.append(key)
            subfolders[:] = sorted(d for d in subfolders if not (here / d).is_symlink())
            files.extend((key, here / name) for name in sorted(names))

    def _report(self, sent: int, total: int, force: bool = False):
        now = perf_counter()
        if force or now - self._lastEmit >= self.PROGRESS_INTERVAL:
            self._lastEmit = now
            self.signals.fileProgress.emit(sent, total)

    def _uploadOne(self, tg: TelegramManager, path: Path, number: int, fileCount: int) -> tuple[str, list[FilePart]]:
        """Upload one file part by part and return (SHA-256 of the file, its parts). The caller registers them in the database.

        A part that fails is sent again up to PART_RETRIES times (retryPart) before the file fails.
        Raises UploadCancelled (from inside the stream) if cancel() was called.
        """
        total = path.stat().st_size
        key = loadOrCreateKey()
        partSize = plainCapacity(tg.maxPartSize)       #what still fits into one message once encrypted
        partCount = ceil(total / partSize)
        label = f"[{number}/{fileCount}] {path.name}"
        uploadLog.info("%s: %s in %d part(s)", label, formatSize(total), partCount)
        if total == 0:
            uploadLog.warning("%s: file is empty, it will be registered without any parts", label)
        self.signals.fileStarted.emit(number, fileCount, path.name, total)
        self._report(0, total, force=True)

        #Honest progress: with the LOCAL Bot API server the bytes reach it over 127.0.0.1 in a blink,
        #and the real (slow) upload to Telegram is invisible until the server answers. So in local mode
        #only parts Telegram has CONFIRMED count, and the dialog is told that it is waiting (fileWaiting).
        #In cloud mode the bytes go straight to Telegram, so bytes sent are real progress.
        local = tg.isLocal
        sentBefore = 0      #bytes of the parts that are confirmed
        sentInPart = 0
        partBytes = 0

        def onBytes(n: int):
            nonlocal sentInPart
            if self._cancel.is_set():
                raise UploadCancelled()
            if local:
                return
            sentInPart = min(sentInPart + n, partBytes)     #the request body is slightly larger than the part (encryption, framing)
            self._report(sentBefore + sentInPart, total)

        parts: list[FilePart] = []
        with open(path, 'rb') as currFile:
            reader = _HashingReader(currFile, hashlib.sha256())
            order = 1
            remaining = total
            while remaining > 0:
                if self._cancel.is_set():
                    raise UploadCancelled()
                size = min(partSize, remaining)     #streamed from disk, never held in memory
                partStarted = perf_counter()
                partBytes = size
                reader.mark()       #start of this part: a failed attempt is read (and hashed) again from here

                def sendPart():
                    nonlocal sentInPart
                    reader.rewind()
                    sentInPart = 0
                    if local:
                        self.signals.fileWaiting.emit(sentBefore, total, order, partCount)
                    uploadLog.info("%s: uploading part %d/%d (%s)...", label, order, partCount, formatSize(size))
                    encrypted = EncryptingReader(reader, size, key)
                    res = tg.sendDocumentPart(encrypted, encryptedSize(size), "part", onBytes)
                    if res == None:
                        raise RuntimeError(f"Telegram rejected part {order}/{partCount}")
                    return res

                #A failed part is tried again (PART_RETRIES times) before the whole file is given up
                res = retryPart(sendPart, f"{label}: part {order}/{partCount}", uploadLog, self._cancel, UploadCancelled)
                result = res["result"]
                doc = result["document"]
                parts.append(FilePart(order, doc["file_id"], doc["file_unique_id"], result.get("message_id"), size))
                elapsed = max(perf_counter() - partStarted, 1e-6)
                uploadLog.info("%s: part %d/%d uploaded in %.1fs (%s/s)", label, order, partCount, elapsed, formatSize(int(size / elapsed)))
                remaining -= size
                sentBefore += size
                order += 1
                self._report(sentBefore, total, force=True)     #this part is confirmed by Telegram
        self._report(total, total, force=True)
        return reader.hexdigest(), parts


class ExplorerWidget:
    """Controller for the explorer screen. See the module docstring for the big picture."""

    #Shared by the GUI thread (class level: created once when this module is imported).
    #Upload workers do NOT use these; they create their own instances.
    db: DatabaseManager = DatabaseManager()
    tg: TelegramManager = TelegramManager()

    @property
    def busy(self) -> bool:
        """An upload/download is running (or its dialog is open), or a runBusy() "please wait" is in progress.
        The second part also keeps the Google Drive sync from replacing the file list under a running operation."""
        return self._transferring or isBusyActive()

    @busy.setter
    def busy(self, value: bool):
        self._transferring = value

    @staticmethod
    def _inWorker(function):
        """Call function(db) with a DatabaseManager that belongs to the CURRENT thread. For code run by runBusy():
        the GUI thread's ExplorerWidget.db must not be used from another thread."""
        db = DatabaseManager()
        try:
            return function(db)
        finally:
            db.connection.close()       #in this thread, not whenever the garbage collector gets to it
            db.connection = None

    def __init__(self, explorerPage: QWidget, sendSignal):
        self.sendSignal = sendSignal    #callback: Application.signal

        self.page: QWidget = explorerPage
        self.page.setWindowTitle("CosmicStorage - Files Explorer")

        #Toolbar widgets (objectNames defined in res/ui/explorer.ui)
        self.backButton: QPushButton = self.page.backButton
        self.backButton.clicked.connect(self.handleBack)

        self.upButton: QPushButton = self.page.upButton
        self.upButton.setIcon(QIcon(toResPath("icons/up.png")))
        self.upButton.pressed.connect(self.handleGoUp)
        
        self.refreshButton: QPushButton = self.page.refreshButton
        self.refreshButton.setIcon(QIcon(toResPath("icons/reload.png")))
        self.refreshButton.pressed.connect(self.handleRefresh)

        self.plusButton: QPushButton = self.page.plusButton
        self.plusButton.setIcon(QIcon(toResPath("icons/plus.png")))
        self.plusButton.pressed.connect(self.handlePlus)

        #Standard Qt icons (follow the OS theme) mark folders and files in the table and on the new-folder button
        style = QApplication.style()
        self.folderIcon = style.standardIcon(QStyle.StandardPixmap.SP_DirIcon)
        self.fileIcon = style.standardIcon(QStyle.StandardPixmap.SP_FileIcon)
        self.newFolderButton: QPushButton = self.page.newFolderButton
        self.newFolderButton.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_FileDialogNewFolder))
        self.newFolderButton.clicked.connect(self.handleNewFolder)

        self.downloadButton: QPushButton = self.page.downloadButton
        self.downloadButton.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_ArrowDown))
        self.downloadButton.clicked.connect(self.handleDownload)

        self.exportButton: QPushButton = self.page.exportButton
        self.exportButton.clicked.connect(self.handleExport)
        self.importButton: QPushButton = self.page.importButton
        self.importButton.clicked.connect(self.handleImport)

        self.pathEdit: QLineEdit = self.page.pathEdit
        self.searchEdit: QLineEdit = self.page.searchEdit
        self.threadPool = QThreadPool()     #runs UploadWorker instances

        self.pathEdit.returnPressed.connect(self.handlePathEntered)    #the path box is editable: Enter navigates
        self.pathEdit.setToolTip("Type a folder path and press Enter to go there (e.g. /Photos/2024, or .. for up). Esc restores the current path.")
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self.pathEdit, activated=self.restorePath).setContext(Qt.ShortcutContext.WidgetShortcut)
        self.searchEdit.returnPressed.connect(self.handleRefresh)       #Enter in the search box runs the search

        self.table : QTableWidget = self.page.table
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)    #double-click opens, it must not edit
        self.table.cellDoubleClicked.connect(self.handleOpenRow)
        self.table.itemSelectionChanged.connect(self.updateDownloadButton)
        #Sorting: click a column header to sort by it, click again to flip ascending/descending. Done by sortRows() when the
        #table is filled (not by Qt's own sorting, which would re-sort rows while they are being filled or renamed).
        self.sortColumn, self.sortDescending = COL_NAME, False
        header = self.table.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.sectionPressed.disconnect()      #the view's own handler would select the whole column (= every row) on a click
        header.sectionEntered.disconnect()
        header.sectionClicked.connect(self.onHeaderClicked)
        #In-place rename. Rows are not editable until F2/"Rename" makes the Name cell of ONE row editable (see startRename).
        self.renamingId: int | None = None      #node id being renamed, None = not renaming
        self.renameNewName: str | None = None  #text the user typed (set by onItemChanged)
        self.table.itemChanged.connect(self.onItemChanged)
        self.table.itemDelegate().closeEditor.connect(self.onEditorClosed)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.showContextMenu)
        #Keyboard shortcuts (the QShortcut objects are children of the page, so they live as long as it does)
        QShortcut(QKeySequence("Ctrl+Shift+N"), self.page, activated=self.handleNewFolder)
        QShortcut(QKeySequence("Alt+Up"), self.page, activated=self.handleGoUp)
        renameShortcut = QShortcut(QKeySequence(Qt.Key.Key_F2), self.table, activated=self.startRename)
        renameShortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            shortcut = QShortcut(QKeySequence(key), self.table, activated=self.handleOpenSelected)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)

        self.currentParent = DatabaseManager.ROOT_ID    #directory currently shown
        self.connected = False                          #True once Telegram answered in show()

        #Progress dialogs (res/ui/uploadProgress.ui, downloadProgress.ui). `busy` is True from the moment an upload
        #or download starts until the user closes its dialog: nothing else may start or change in between.
        self.busy = False
        self.inDialog = False       #a (possibly native) file dialog is open: sync must not replace the file list now
        self.uploadDialog = UploadProgressDialog(self.page)
        self.uploadDialog.uploadFinished.connect(self.onUploadFinished)
        self.uploadDialog.closed.connect(self.onTransferDialogClosed)
        self.uploadDialog.retryRequested.connect(self.retryUpload)
        self.downloadDialog = DownloadProgressDialog(self.page)
        self.downloadDialog.closed.connect(self.onTransferDialogClosed)
        self.downloadDialog.retryRequested.connect(self.retryDownload)
        self.downloadDir = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)   #last chosen

        #Row drag & drop (move): see viewportEvent(). Qt's own item drag is off; the viewport accepts drops
        #and its event filters decide: OS file URLs -> upload (EventFilter), our own rows -> move (viewportEvent).
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)    #Ctrl/Shift-click several rows to move them together
        self.table.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)
        self.table.setAcceptDrops(False)
        self.table.viewport().setAcceptDrops(True)
        self.dragStart: QPoint | None = None    #where the left button went down (viewport coordinates) while it may become a drag
        self.dragRow = -1                       #the row that was pressed
        self.pressedRows: list[int] = []        #rows that were selected before that press changed the selection
        self.dropRow = -1                       #folder row currently highlighted as the drop target
        #Cut/copy waiting to be pasted: (is cut, [(node id, created_at)]). created_at guards against SQLite
        #giving a deleted node's id to a new one.
        self.clipboard: tuple[bool, list[tuple[int, str]]] | None = None
        for keys, action in ((QKeySequence.StandardKey.Cut, self.handleCut), (QKeySequence.StandardKey.Copy, self.handleCopy),
                             (QKeySequence.StandardKey.Paste, self.handlePaste), (QKeySequence.StandardKey.Delete, self.handleDelete)):
            QShortcut(QKeySequence(keys), self.page, activated=action)     #text boxes still get their own Ctrl+X/C/V and Del
        self.rowDragFilter = CallbackFilter(self.viewportEvent, self.page)     #keep a reference
        self.table.viewport().installEventFilter(self.rowDragFilter)
        #(old comment, still true for the page:) the table must not accept drops itself (it would reject file URLs
        #and block the event from reaching the page), so the page gets the drops via an event filter.
        self.page.setAcceptDrops(True)
        self.eventFilter = EventFilter(self.onFilesUpload, self.page)   #keep a reference or it is garbage collected
        self.page.installEventFilter(self.eventFilter)
        self.table.viewport().installEventFilter(self.eventFilter)      #files dropped on the table upload too

        self.loadFileList()

    def backupDatabase(self):
        """On shutdown (Application.aboutToQuit, before the local Bot API server stops) an encrypted copy of
        the database, the index of everything stored, is uploaded to Telegram as a backup."""
        if not self.connected:
            return
        log.info("Uploading an encrypted backup of the database to Telegram...")
        try:
            ok = self.tg.sendDocument(encryptedDatabaseBackup()) != None
        except Exception as e:
            log.error("Database backup failed (%s)", type(e).__name__)
            ok = False
        log.info("Database backup %s", "uploaded" if ok else "FAILED (see the error above)")

    @contextmanager
    def _dialogOpen(self):
        previous, self.inDialog = self.inDialog, True
        try:
            yield
        finally:
            self.inDialog = previous

    def currentPath(self) -> str:
        return ExplorerWidget.db.getPath(self.currentParent)

    def reloadAfterSync(self, path: str):
        """Sync replaced the file list. `path` is where the user was; ids may differ now."""
        db = ExplorerWidget.db
        nodeId = db.resolvePath(path)
        node = db.getNode(nodeId) if nodeId is not None else None
        self.currentParent = nodeId if node and node["is_directory"] else DatabaseManager.ROOT_ID
        self.clipboard = None
        self.loadFileList()

    def showDriveStatus(self, text: str, problem: bool):
        self.page.driveButton.setText("Drive (!)" if problem else "Drive")
        self.page.driveButton.setToolTip(f"Google Drive backup: {text}")

    @Slot()
    def handleExport(self):
        if not self.busy:
            with self._dialogOpen():
                exportDialog(self.page)

    @Slot()
    def handleImport(self):
        if self.busy:
            return
        with self._dialogOpen():
            imported = importDialog(self.page)
        if imported:
            self.sendSignal(Signals.BACKUP_IMPORTED)

    def reset(self):
        """Forget everything about the previous database (after an import) and show the root folder."""
        self.clipboard = None
        self.searchEdit.clear()
        self.currentParent = DatabaseManager.ROOT_ID
        self.loadFileList()

    def onFilesUpload(self, fileNames):
        """Start uploading local files (list of paths) into the directory currently shown.

        Ignored while another upload (or its progress dialog) is still open.
        """
        if not fileNames:
            return
        if self.busy:
            log.warning("Ignored %d dropped/selected item(s): another transfer is in progress", len(fileNames))
            return
        destination = ExplorerWidget.db.getPath(self.currentParent)
        log.info("Queued %d item(s) for upload into %s", len(fileNames), destination)
        self._setBusy(True)
        self.worker = UploadWorker(files=fileNames, parentId = self.currentParent)
        self.uploadDialog.begin(self.worker, len(fileNames), destination)     #connects to the worker's signals and opens the dialog
        self.threadPool.start(self.worker)

    def retryUpload(self, failures: list[UploadFailure]):
        """\"Retry failed\" in the upload dialog (which stays open, so `busy` stays set): upload only those items again."""
        parentId = self.worker.parentId
        destination = ExplorerWidget.db.getPath(parentId)
        log.info("Retrying %d failed upload item(s) into %s", len(failures), destination)
        self.worker = UploadWorker(files=[], parentId=parentId, retry=failures)
        self.uploadDialog.begin(self.worker, len(failures), destination)
        self.uploadDialog.noteLabel.setText(f"Retrying {len(failures)} failed item(s) into: {destination}")
        self.threadPool.start(self.worker)

    def retryDownload(self, failures: list):
        """\"Retry failed\" in the download dialog: download only those items again, into the folders they failed in."""
        destination = str(self.downloadWorker.destination)
        log.info("Retrying %d failed download item(s)", len(failures))
        self.downloadWorker = DownloadWorker([], destination, retry=failures)
        self.downloadDialog.begin(self.downloadWorker, len(failures), destination)
        self.downloadDialog.noteLabel.setText(f"Retrying {len(failures)} failed item(s). Saving to: {destination}")
        self.threadPool.start(self.downloadWorker)

    def onUploadFinished(self, result: UploadResult):
        """The worker ended (done, failed or cancelled): show what is now in the database."""
        self.loadFileList()

    def onTransferDialogClosed(self):
        """The user closed a progress dialog: other actions are allowed again."""
        self._setBusy(False)

    def _setBusy(self, busy: bool):
        self.busy = busy
        for button in (self.plusButton, self.backButton, self.newFolderButton, self.exportButton, self.importButton):
            button.setEnabled(not busy)
        self.updateDownloadButton()

    @Slot()
    def updateDownloadButton(self):
        self.downloadButton.setEnabled(not self.busy and bool(self.table.selectedItems()))

    @Slot()
    def loadFileList(self, selectId: int | None = None):
        """(Re)fill the table: search results if the search box has text, else the current directory.

        Each cell stores the node id in Qt.UserRole so the database row can be found from a table row
        (open a folder, ...). Folders get a folder icon, files a file icon. `selectId` selects that node's row afterwards.
        """
        self.dropRow = -1
        search = self.searchEdit.text().strip()
        searching = len(search) > 0
        if searching:
            #A regex over every name in the tree: slow on a big file list, so not on the GUI thread
            rows = runBusy(lambda: self._inWorker(lambda db: db.search(search)), "Searching...", self.page)
            log.debug("Search '%s': %d hit(s)", search, len(rows))
        else:
            rows = ExplorerWidget.db.listChildren(self.currentParent)
            log.debug("Listing directory id %d: %d entrie(s)", self.currentParent, len(rows))

        if not searching and self.sortColumn == COL_LOCATION:       #that column is hidden outside of searches
            self.sortColumn, self.sortDescending = COL_NAME, False
        rows = sortRows(rows, self.sortColumn, self.sortDescending, foldersFirst=not searching)

        self.pathEdit.setText(ExplorerWidget.db.getPath(self.currentParent))
        self.upButton.setEnabled(self.currentParent != DatabaseManager.ROOT_ID)     #nothing above the root

        #Redrawing after every inserted cell is what makes a big folder slow to show: paint once at the end
        self.table.setUpdatesEnabled(False)
        try:
            headers = ["Name", "Size", "Type", "Date Added", "Location"]
            self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
            self.table.setRowCount(len(rows))
            self.table.setColumnCount(len(headers))
            self.table.setHorizontalHeaderLabels(headers)
            self.table.setColumnHidden(4, not searching)   #Location only matters for search results
            self.table.verticalHeader().setVisible(False)
            self.table.setAlternatingRowColors(True)

            for i, row in enumerate(rows):
                isDir = bool(row["is_directory"])
                flag = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled     #drag & drop is handled by viewportEvent, not by item flags

                cells = [
                    row["name"],
                    "" if isDir else formatSize(row["size_bytes"]),
                    "Folder" if isDir else (row["mime_type"] or "File"),
                    formatTimestamp(row["created_at"]),
                    row.get("location", ""),
                ]
                for col, text in enumerate(cells):
                    item = QTableWidgetItem(text)
                    item.setFlags(flag)
                    item.setData(Qt.ItemDataRole.UserRole, row["id"])   #node id, for rename/open later
                    if col == 0:
                        item.setIcon(self.folderIcon if isDir else self.fileIcon)
                    self.table.setItem(i, col, item)
                if selectId is not None and row["id"] == selectId:
                    self.table.selectRow(i)
                    self.table.scrollToItem(self.table.item(i, 0))

            self.table.horizontalHeader().setSortIndicator(
                self.sortColumn, Qt.SortOrder.DescendingOrder if self.sortDescending else Qt.SortOrder.AscendingOrder)
            self.table.resizeColumnsToContents()
            self.table.resizeRowsToContents()
        finally:
            self.table.setUpdatesEnabled(True)
        self._markCut()
        self.updateDownloadButton()

    @Slot(int)
    def onHeaderClicked(self, column: int):
        """Header click: sort by that column (ascending first); clicking the sorted column flips the direction."""
        if self.renamingId is not None:         #redrawing the table now would destroy the rename editor
            return
        if column == self.sortColumn:
            self.sortDescending = not self.sortDescending
        else:
            self.sortColumn, self.sortDescending = column, False
        selected = {i for i in self._selectedIds()}
        current = self._nodeIdAt(self.table.currentRow()) if self.table.currentRow() >= 0 else None
        scroll = self.table.verticalScrollBar().value()
        self.loadFileList()
        #Same rows selected as before; the table was rebuilt in the new order (and kept the selection of the OLD row numbers)
        self.table.clearSelection()
        if selected:
            model = self.table.selectionModel()
            for row in range(self.table.rowCount()):
                nodeId = self._nodeIdAt(row)
                if nodeId in selected:
                    model.select(self.table.model().index(row, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
                if nodeId == current:
                    model.setCurrentIndex(self.table.model().index(row, 0), QItemSelectionModel.SelectionFlag.NoUpdate)
        self.table.verticalScrollBar().setValue(scroll)

    def show(self, busyParent: QWidget | None = None) -> bool:
        """Called by Application after the start-up screen: start the local Bot API server (local mode) and connect to
        Telegram, then show the explorer. That takes a while (a first-time download, the server starting, up to ~10 s
        of retries), so it runs behind a busy dialog with a Cancel button (`busyParent`: the window it covers).
        Returns False, with the explorer still hidden, if the user cancelled or it failed (a message was shown)."""
        ExplorerWidget.tg.refreshIdentity()     #pick up credentials just entered on the start-up screen
        local = BotApiServer.isConfigured()
        if not local and not localModeEnabled():
            log.info("Cloud mode (local mode unticked on the start-up screen): using the hosted Bot API, 20 MB parts")
        elif not local:
            log.warning("Local mode is on but no API ID/Hash is saved: using the hosted Bot API, 20 MB parts")
        try:
            runBusy(self._connect, "Starting the local Bot API server..." if local else "Connecting to Telegram...",
                    busyParent or self.page, cancellable=True,
                    detail="This can take a few seconds, longer the first time." if local else "")
        except BotApiCancelled:
            log.info("Connecting cancelled by the user")
            return False
        except Exception as e:
            log.error("Could not connect: %s", describeError(e))
            QMessageBox.critical(busyParent or self.page, "CosmicStorage", f"Could not connect to Telegram.\n\n{describeError(e, 400)}")
            return False
        mode = "Local mode: parts up to 200 MB" if BotApiServer.isConfigured() else "Cloud mode: 20 MB parts"
        self.page.setWindowTitle(f"CosmicStorage - Files Explorer - {mode}")
        log.info("Telegram bot connected")
        self.connected = True
        self.page.show()
        return True

    def _connect(self):
        """show()'s slow part, run by runBusy() on a pool thread: start the local server if wanted, then wait until
        Telegram answers. Raises BotApiCancelled if the user pressed Cancel; a local server it started is stopped
        again when this fails, so the next Start begins from scratch (with the then current settings)."""
        cancel = busyCancelEvent()
        try:
            if BotApiServer.isConfigured():
                log.info("Starting the local Bot API server (200 MB parts mode)...")
                setBusyMessage("Starting the local Bot API server...")

                def downloading(done: int, total: int):
                    setBusyMessage("Downloading the Bot API server (first start only)... "
                                   + (f"{formatSize(done)} of {formatSize(total)}" if total else formatSize(done)))

                try:
                    BotApiServer.start(cancel=cancel, progress=downloading)
                except BotApiCancelled:
                    raise
                except BotApiError as e:
                    log.error("Local Bot API server unavailable: %s", e)
                    raise
            setBusyMessage("Connecting to Telegram...")
            log.info("Connecting to Telegram...")
            attempts = 100
            while not ExplorerWidget.tg.getAuth():
                if cancel.is_set():
                    raise BotApiCancelled("Cancelled while connecting to Telegram.")
                if attempts <= 0:
                    log.error("Telegram Bot API could not be reached after repeated attempts")
                    raise RuntimeError("Telegram Bot API was unable to be accessed")
                cancel.wait(0.1)
                attempts -= 1
        except BaseException:
            BotApiServer.stop()
            raise

    def close(self):
        self.connected = False      #no database backup on quit while this screen is away (the Bot API server may be stopped)
        self.page.setVisible(False)

    @Slot()
    def handleBack(self):
        """'Start Up' button: back to the settings screen."""
        if self.busy:
            return
        self.sendSignal(Signals.GO_TO_START_UP)

    def navigateTo(self, directoryId: int, selectId: int | None = None):
        """Show another directory (clears the search box, which would otherwise keep showing its results)."""
        self.currentParent = directoryId
        self.searchEdit.clear()
        log.info("Now in %s", ExplorerWidget.db.getPath(directoryId))
        self.loadFileList(selectId)

    @Slot()
    def handleGoUp(self):
        """Up button / Alt+Up: go to the parent directory. Does nothing in the root. The folder just left stays selected."""
        if self.currentParent == DatabaseManager.ROOT_ID:
            return
        node = ExplorerWidget.db.getNode(self.currentParent)
        parent = node["parent_id"] if node and node["parent_id"] is not None else DatabaseManager.ROOT_ID
        self.navigateTo(parent, selectId=self.currentParent)

    @Slot()
    def restorePath(self):
        """Put the path of the folder being viewed back into the path box (discards what was typed)."""
        self.pathEdit.setText(ExplorerWidget.db.getPath(self.currentParent))

    @Slot()
    def handlePathEntered(self):
        """Enter in the path box: go to the typed folder. On any problem the box shows the current path again."""
        typed = self.pathEdit.text().strip()
        if self.busy or not typed:
            self.restorePath()
            return
        db = ExplorerWidget.db
        nodeId = db.resolvePath(typed, self.currentParent)
        node = db.getNode(nodeId) if nodeId is not None else None
        if node is None:
            problem = f"The folder '{typed}' does not exist."
        elif not node["is_directory"]:
            problem = f"'{typed}' is a file, not a folder."
        else:
            problem = None
        if problem:
            log.warning("Path box: %s", problem)
            QMessageBox.warning(self.page, "Go to folder", problem)
            self.restorePath()
            return
        self.navigateTo(nodeId)     #also rewrites the box with the canonical path (the stored letter case)
        self.table.setFocus()

    def _nodeIdAt(self, row: int) -> int | None:
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def openNode(self, nodeId: int | None):
        """Open a directory; a file is downloaded."""
        if nodeId is None or self.busy:
            return
        node = ExplorerWidget.db.getNode(nodeId)
        if node and node["is_directory"]:
            self.navigateTo(nodeId)
        elif node:
            self.download([nodeId])

    @Slot(int, int)
    def handleOpenRow(self, row: int, _column: int):
        """Double-click on a row."""
        self.openNode(self._nodeIdAt(row))

    @Slot()
    def handleOpenSelected(self):
        """Enter key on the table: open the current folder, or download the selection if it is on a file."""
        row = self.table.currentRow()
        if row < 0:
            return
        nodeId = self._nodeIdAt(row)
        ids = self._selectedIds()
        node = ExplorerWidget.db.getNode(nodeId)
        if node and not node["is_directory"] and nodeId in ids:
            self.download(ids)
        else:
            self.openNode(nodeId)

    # ---- download ---------------------------------------------------------------------------------

    @Slot()
    def handleDownload(self):
        """Toolbar button / right-click: download everything selected (folders with all their contents)."""
        self.download(self._selectedIds())

    def download(self, nodeIds: list[int]):
        """Ask for a local folder and download `nodeIds` into it (see widgets/DownloadWorker.py)."""
        if not nodeIds or self.busy or self.renamingId is not None:
            return
        with self._dialogOpen():        #`nodeIds` must stay valid until the worker has them
            destination = QFileDialog.getExistingDirectory(self.page, "Download to", self.downloadDir)
        if not destination:
            return
        self.downloadDir = destination
        self._setBusy(True)
        self.downloadWorker = DownloadWorker(nodeIds, destination)
        self.downloadDialog.begin(self.downloadWorker, len(nodeIds), destination)
        self.threadPool.start(self.downloadWorker)

    # ---- drag & drop: move rows into a folder ----------------------------------------------------

    def viewportEvent(self, obj, event: QEvent) -> bool:
        """Event filter of the table's viewport. Starts a drag from the rows and handles drops of our own rows.
        Everything else (and OS file drags, handled by EventFilter) is left alone. All positions are VIEWPORT coordinates."""
        t = event.type()
        if t == QEvent.Type.MouseButtonPress:
            pos = event.position().toPoint()
            item = self.table.itemAt(pos)
            ok = event.button() == Qt.MouseButton.LeftButton and item is not None
            self.dragStart, self.dragRow = (pos, item.row()) if ok else (None, -1)
            self.pressedRows = sorted({i.row() for i in self.table.selectedItems()})    #the table has not seen the press yet
            return False                    #the table still does its normal selection
        if t == QEvent.Type.MouseButtonRelease:
            self.dragStart = None
            return False
        if t == QEvent.Type.MouseMove:
            if self.dragStart is None or not event.buttons() & Qt.MouseButton.LeftButton:
                return False
            if (event.position().toPoint() - self.dragStart).manhattanLength() >= QApplication.startDragDistance():
                self.dragStart = None
                self.startRowDrag()
            #Consume EVERY move of a pressed row, also the ones below the drag distance: the table would treat them
            #as drag-selecting and replace a Ctrl/Shift multi-selection with the rows under the cursor.
            return True
        if t in (QEvent.Type.DragEnter, QEvent.Type.DragMove) and event.mimeData().hasFormat(RowDragMime):
            event.setDropAction(Qt.DropAction.MoveAction)
            if t == QEvent.Type.DragEnter:
                #ALWAYS accept the enter: Qt only sends DragMove/Drop to a widget that accepted the enter. The drag starts on the
                #grabbed row (not a valid target); refusing there made it necessary to leave the table and come back.
                #Whether the spot under the cursor is a valid target is decided on every DragMove.
                event.accept()
            ids = self._decodeDragIds(event.mimeData())
            target = self._dropTarget(event.position().toPoint(), ids)
            self._highlightDropRow(self.table.rowAt(event.position().toPoint().y()) if target is not None else -1)
            if t == QEvent.Type.DragMove:
                event.accept() if target is not None else event.ignore()
            return True
        if t == QEvent.Type.DragLeave:
            self._highlightDropRow(-1)
            return False
        if t == QEvent.Type.Drop and event.mimeData().hasFormat(RowDragMime):
            ids = self._decodeDragIds(event.mimeData())
            target = self._dropTarget(event.position().toPoint(), ids)
            self._highlightDropRow(-1)
            if target is None:
                event.ignore()
                return True
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
            #Not now: the table is rebuilt (and message boxes may open) after the move, which must not happen
            #inside the drop event of the drag that is still finishing.
            QTimer.singleShot(0, partial(self.moveInto, ids, target))
            return True
        return False

    @staticmethod
    def _decodeDragIds(mime: QMimeData) -> list[int]:
        try:
            return [int(i) for i in json.loads(bytes(mime.data(RowDragMime)).decode("utf-8"))]
        except (ValueError, TypeError):
            return []

    def _dropTarget(self, pos: QPoint, draggedIds: list[int]) -> int | None:
        """Node id of the folder row under `pos` if the dragged rows may be dropped on it, else None."""
        row = self.table.rowAt(pos.y())
        nodeId = self._nodeIdAt(row) if row >= 0 else None
        if nodeId is None or nodeId in draggedIds or not draggedIds or self.busy:
            return None
        node = ExplorerWidget.db.getNode(nodeId)
        return nodeId if node and node["is_directory"] else None

    def _highlightDropRow(self, row: int):
        """Tint the folder row that would receive the drop (-1 = none). Rebuilding the table also clears it."""
        if row == self.dropRow:
            return
        tint = QBrush(self.table.palette().highlight().color().lighter(150))
        for r, brush in ((self.dropRow, None), (row, tint)):
            for col in range(self.table.columnCount()):
                item = self.table.item(r, col) if r >= 0 else None
                if item is not None:
                    item.setData(Qt.ItemDataRole.BackgroundRole, brush)
        self.dropRow = row

    def startRowDrag(self):
        """The mouse moved far enough with the button down on a row: drag the selected rows (or just the pressed one)."""
        if self.busy or self.renamingId is not None:
            return
        if self.dragRow in self.pressedRows:
            #Grabbed a selected row: drag everything that was selected, even if Ctrl/Shift was still held
            #and the press itself deselected some of it. Put the highlight back to match.
            rows = self.pressedRows
            flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
            for r in rows:
                self.table.selectionModel().select(self.table.model().index(r, 0), flags)
        else:
            rows = sorted({i.row() for i in self.table.selectedItems()})
            if self.dragRow not in rows:
                rows = [self.dragRow]
        ids = [i for i in (self._nodeIdAt(r) for r in rows) if i is not None]
        if not ids:
            return
        mime = QMimeData()
        mime.setData(RowDragMime, json.dumps(ids).encode("utf-8"))
        drag = QDrag(self.table)
        drag.setMimeData(mime)
        first = self.table.item(rows[0], 0)
        if first is not None:
            drag.setPixmap(first.icon().pixmap(32, 32))
        log.debug("Dragging %d item(s)", len(ids))
        drag.exec(Qt.DropAction.MoveAction)
        self._highlightDropRow(-1)

    # ---- cut / copy / paste -----------------------------------------------------------------------

    def _selectedIds(self) -> list[int]:
        rows = sorted({i.row() for i in self.table.selectedItems()})
        return [i for i in map(self._nodeIdAt, rows) if i is not None]

    def _setClipboard(self, cut: bool):
        if self.busy or self.renamingId is not None:
            return
        nodes = [ExplorerWidget.db.getNode(i) for i in self._selectedIds()]
        entries = [(n["id"], n["created_at"]) for n in nodes if n]
        if not entries:
            return
        self.clipboard = (cut, entries)
        self._markCut()
        log.info("%s %d item(s)", "Cut" if cut else "Copied", len(entries))

    @Slot()
    def handleCut(self):
        self._setClipboard(True)

    @Slot()
    def handleCopy(self):
        self._setClipboard(False)

    @Slot()
    def handlePaste(self, targetId: int | None = None):
        """Paste into `targetId`, by default the folder being viewed. A cut is used up once something moved;
        a copy can be pasted again and again."""
        if self.busy or self.renamingId is not None or self.clipboard is None:
            return
        cut, entries = self.clipboard
        ids = [i for i, created in entries if (ExplorerWidget.db.getNode(i) or {}).get("created_at") == created]
        if not ids:
            self.clipboard = None
            return
        if targetId is None:
            targetId = self.currentParent
            self.searchEdit.clear()     #show the folder that is pasted into, not the search results
        result = self._transfer(ids, targetId, copy=not cut)
        if cut and result is not None and result.moved:
            self.clipboard = None
            self._markCut()

    def _markCut(self):
        """Grey out the rows that are cut and waiting to be pasted."""
        cut = {i for i, _ in self.clipboard[1]} if self.clipboard and self.clipboard[0] else set()
        grey = QBrush(self.table.palette().color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text))
        for row in range(self.table.rowCount()):
            brush = grey if self._nodeIdAt(row) in cut else None
            for col in range(self.table.columnCount()):
                item = self.table.item(row, col)
                if item is not None:
                    item.setData(Qt.ItemDataRole.ForegroundRole, brush)

    # ---- delete -----------------------------------------------------------------------------------

    @Slot()
    def handleDelete(self):
        """Del / right-click: delete the selected files and folders after the user confirmed."""
        if self.busy or self.renamingId is not None:
            return
        db = ExplorerWidget.db
        selected = self._selectedIds()
        if not selected:
            return
        try:
            #Finding what goes (folders with everything in them) can take long: not on the GUI thread
            preview = runBusy(lambda: self._inWorker(lambda wdb: self._deletePreview(wdb, selected)),
                              "Reading the selected folders...", self.page)
        except Exception as e:
            log.exception("Could not read what to delete")
            QMessageBox.warning(self.page, "Delete", f"Could not read the selection ({type(e).__name__}). Nothing was deleted.")
            return
        if not preview["nodes"] or not self.confirmDelete(preview):
            return
        ids = [n["id"] for n in preview["nodes"]]
        try:
            runBusy(lambda: self._inWorker(lambda wdb: wdb.deleteNodes(ids)),
                    f"Deleting {len(ids)} item(s)...", self.page)
        except Exception as e:
            log.exception("Delete failed")
            QMessageBox.warning(self.page, "Delete", f"Could not delete ({type(e).__name__}). Nothing was deleted.")
        if db.getNode(self.currentParent) is None:      #deleted from search results while viewing a folder inside it
            self.currentParent = DatabaseManager.ROOT_ID
        self.loadFileList()

    DELETE_PREVIEW_ROWS = 5000      #the confirmation lists at most this many entries; a bigger tree would freeze the dialog

    @staticmethod
    def _deletePreview(db: DatabaseManager, nodeIds: list[int]) -> dict:
        """What a delete of `nodeIds` removes, for confirmDelete(). Runs on a worker thread, with ITS OWN `db`.

        Returns {"nodes": the top-level nodes, "entries": [(label, node, children)] as a nested list limited to
        DELETE_PREVIEW_ROWS rows, "files": count, "folders": count, "hidden": rows left out of `entries`}."""
        nodes = db.topLevelNodes(nodeIds)
        counts = {"files": 0, "folders": 0, "shown": 0}
        limit = ExplorerWidget.DELETE_PREVIEW_ROWS

        def collect(node: dict, label: str) -> tuple | None:
            counts["folders" if node["is_directory"] else "files"] += 1
            entry = None
            if counts["shown"] < limit:
                counts["shown"] += 1
                entry = (label, node, [])
            if node["is_directory"]:
                for child in db.listChildren(node["id"]):
                    sub = collect(child, child["name"])
                    if entry is not None and sub is not None:
                        entry[2].append(sub)
            return entry

        entries = [e for e in (collect(n, db.getPath(n["id"])) for n in nodes) if e is not None]   #full path: search results come from anywhere
        total = counts["files"] + counts["folders"]
        return {"nodes": nodes, "entries": entries, "files": counts["files"], "folders": counts["folders"],
                "hidden": total - counts["shown"]}

    def confirmDelete(self, preview: dict) -> bool:
        """"Are you sure?" dialog listing everything that will go, folder contents included (see _deletePreview).
        Cancel is the default."""
        dialog = QDialog(self.page)
        dialog.setWindowTitle("Confirm delete")
        dialog.resize(480, 380)
        tree = QTreeWidget()
        tree.setHeaderLabels(["Name", "Size"])
        tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)

        def add(parent, entry):
            label, node, children = entry
            isDir = bool(node["is_directory"])
            item = QTreeWidgetItem(parent, [label, "" if isDir else formatSize(node["size_bytes"])])
            item.setIcon(0, self.folderIcon if isDir else self.fileIcon)
            for child in children:
                add(item, child)

        tree.setUpdatesEnabled(False)
        for entry in preview["entries"]:
            add(tree, entry)
        if preview["hidden"]:
            QTreeWidgetItem(tree, [f"... and {preview['hidden']} more item(s) not listed", ""])
        tree.expandAll()
        tree.resizeColumnToContents(0)
        tree.setUpdatesEnabled(True)

        question = QLabel(f"Are you sure you want to delete {preview['files']} file(s) and {preview['folders']} folder(s)?")
        note = QLabel("This cannot be undone. They are removed from CosmicStorage only: "
                      "the uploaded data stays in the Telegram chat.")
        note.setWordWrap(True)
        buttons = QDialogButtonBox()
        buttons.addButton("Delete", QDialogButtonBox.ButtonRole.AcceptRole).setAutoDefault(False)
        cancel = buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        cancel.setDefault(True)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        for widget in (question, tree, note, buttons):
            layout.addWidget(widget)
        cancel.setFocus()
        confirmed = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()
        return confirmed

    def moveInto(self, nodeIds: list[int], targetId: int):
        """Drag & drop: move the dragged nodes into the folder `targetId`."""
        if not self.busy:
            self._transfer(nodeIds, targetId, copy=False)

    def _transfer(self, nodeIds: list[int], targetId: int, copy: bool):
        """Move or copy nodes into `targetId` (see DatabaseManager.moveNodes / copyNodes for the rules) and redraw.
        Returns the MoveResult, or None if nothing could be done. A message appears when something was not
        moved/copied, or a move had to rename something."""
        title, verb = ("Copy", "copied") if copy else ("Move", "moved")
        try:
            #Selecting many items makes the database work take a while (it checks every item against the others)
            result = runBusy(lambda: self._inWorker(lambda db: (db.copyNodes if copy else db.moveNodes)(nodeIds, targetId)),
                             f"{'Copying' if copy else 'Moving'} {len(nodeIds)} item(s)...", self.page)
        except MoveBlocked as e:
            log.warning("%s blocked: %s", title, e)
            QMessageBox.warning(self.page, title, str(e))
            return
        except Exception as e:
            log.exception("%s failed", title)
            QMessageBox.warning(self.page, title, f"The items could not be {verb} ({type(e).__name__}).")
            return
        self.loadFileList()
        renamed = [] if copy else result.renamed       #a copy getting ' (2)' is expected, no need to say so
        if not renamed and not result.blocked:
            return result
        parts = []
        if result.moved:
            parts.append(f"{verb.capitalize()} {result.moved} item(s) to {ExplorerWidget.db.getPath(targetId)}.")
        if renamed:
            parts.append("Renamed because the name was already used there:\n" + "\n".join(f"  {old}  ->  {new}" for old, new in renamed))
        if result.blocked:
            parts.append(f"Not {verb}:\n" + "\n".join(f"  {name}: {reason}" for name, reason in result.blocked))
        for line in result.blocked:
            log.warning("%s blocked: %s: %s", title, *line)
        box = QMessageBox.warning if result.blocked else QMessageBox.information
        box(self.page, title, "\n\n".join(parts))
        return result

    @staticmethod
    def checkName(parentId: int, name: str, excludeId: int | None = None) -> str | None:
        """Why `name` cannot be used in directory `parentId` (a sentence for the user), or None if it is fine.
        `excludeId` is the node being renamed, so it does not clash with itself."""
        if not name:
            return "The name cannot be empty."
        if "/" in name or "\\" in name:
            return "The name cannot contain / or \\."
        if name in (".", ".."):
            return "That name is not allowed."
        if ExplorerWidget.db.nameExists(parentId, name, excludeId):
            return f"A file or folder named '{name}' already exists here."
        return None

    @Slot()
    def startRename(self):
        """F2 / context menu: edit the name of the selected row in place."""
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        if item is None or self.busy or self.renamingId is not None:
            return
        self.renamingId = item.data(Qt.ItemDataRole.UserRole)
        self.renameNewName = None
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        self.table.setCurrentItem(item)
        self.table.editItem(item)
        editor = QApplication.focusWidget()
        if isinstance(editor, QLineEdit) and self.table.isAncestorOf(editor):       #like Explorer: select the name without its extension
            node = ExplorerWidget.db.getNode(self.renamingId)
            stem = item.text() if node and node["is_directory"] else Path(item.text()).stem
            editor.setSelection(0, len(stem) or len(item.text()))

    @Slot(QTableWidgetItem)
    def onItemChanged(self, item: QTableWidgetItem):
        """The editor committed a new text. Only remembered here; onEditorClosed applies it (the table must not be rebuilt
        while its editor is still being closed)."""
        if self.renamingId is not None and item.column() == 0 and item.data(Qt.ItemDataRole.UserRole) == self.renamingId:
            self.renameNewName = item.text()

    def onEditorClosed(self, *_):
        QTimer.singleShot(0, self.finishRename)

    @Slot()
    def finishRename(self):
        """The editor is gone: save the new name if it changed and is valid, then redraw the table (which also
        restores the old text when the rename was cancelled or refused)."""
        nodeId, typed = self.renamingId, self.renameNewName
        if nodeId is None:
            return
        newName = (typed or "").strip()
        self.renamingId = self.renameNewName = None
        node = ExplorerWidget.db.getNode(nodeId)
        if node and newName and newName != node["name"]:
            problem = self.checkName(node["parent_id"], newName, excludeId=nodeId)
            if problem is None:
                try:
                    ExplorerWidget.db.renameNode(nodeId, newName)
                except (sqlite3.Error, ValueError) as e:
                    log.exception("Could not rename node %d", nodeId)
                    problem = f"Could not rename ({type(e).__name__})."
            if problem is not None:
                log.warning("Rename rejected: %s", problem)
                QMessageBox.warning(self.page, "Rename", problem)
        elif node and typed is not None and not newName:
            QMessageBox.warning(self.page, "Rename", "The name cannot be empty.")
        self.loadFileList(selectId=nodeId)

    @Slot()
    def handleNewFolder(self):
        """Ask for a name and create a folder inside the directory being viewed (button, Ctrl+Shift+N, context menu)."""
        if self.busy:
            return
        here = ExplorerWidget.db.getPath(self.currentParent)
        name, ok = QInputDialog.getText(self.page, "New folder", f"Create a folder in {here}:", text="New folder")
        if not ok:
            return
        name = name.strip()
        problem = self.checkName(self.currentParent, name)
        if problem is None:
            try:
                newId = ExplorerWidget.db.createDirectory(self.currentParent, name)
            except Exception as e:
                log.exception("Could not create folder '%s'", name)
                problem = f"Could not create the folder ({type(e).__name__})."
        if problem is not None:
            log.warning("New folder rejected: %s", problem)
            QMessageBox.warning(self.page, "New folder", problem)
            return
        self.searchEdit.clear()
        self.loadFileList(selectId=newId)

    @Slot(object)
    def showContextMenu(self, pos):
        """Right-click in the table: Open, Rename, Download, Cut, Copy, Delete, Paste, Up, New folder, Upload files.
        Right-clicking a selected row keeps the whole selection, so Cut/Copy act on all of it."""
        #For a scroll area (QTableWidget) `pos` is relative to the VIEWPORT, which starts below the header row.
        #Mapping it through the table itself would shift it down by the header height and pick the row above.
        globalPos = self.table.viewport().mapToGlobal(pos)
        item = self.table.itemAt(pos)
        menu = QMenu(self.table)
        def add(text, slot, keys=None, enabled=True):
            action = menu.addAction(text, slot)
            if keys is not None:
                action.setShortcut(QKeySequence(keys))
            action.setEnabled(enabled and not self.busy)

        folderId = None
        if item is not None:
            if not item.isSelected():
                self.table.selectRow(item.row())
            self.table.selectionModel().setCurrentIndex(self.table.model().index(item.row(), 0),
                                                        QItemSelectionModel.SelectionFlag.NoUpdate)
            if len(self._selectedIds()) == 1:       #Open and Rename act on one item only
                nodeId = item.data(Qt.ItemDataRole.UserRole)
                node = ExplorerWidget.db.getNode(nodeId)
                if node and node["is_directory"]:
                    folderId = nodeId
                    add("Open", lambda: self.openNode(nodeId))
                add("Rename", self.startRename, Qt.Key.Key_F2)
                menu.addSeparator()
            add("Download", self.handleDownload)
            add("Cut", self.handleCut, QKeySequence.StandardKey.Cut)
            add("Copy", self.handleCopy, QKeySequence.StandardKey.Copy)
            add("Delete", self.handleDelete, QKeySequence.StandardKey.Delete)
        add("Paste", lambda: self.handlePaste(), QKeySequence.StandardKey.Paste, self.clipboard is not None)
        if folderId is not None:
            add("Paste into folder", lambda: self.handlePaste(folderId), enabled=self.clipboard is not None)
        menu.addSeparator()
        up = menu.addAction("Up one folder", self.handleGoUp)
        up.setEnabled(self.currentParent != DatabaseManager.ROOT_ID)
        newFolder = menu.addAction("New folder", self.handleNewFolder)
        newFolder.setShortcut(QKeySequence("Ctrl+Shift+N"))
        upload = menu.addAction("Upload files...", self.handlePlus)
        newFolder.setEnabled(not self.busy)
        upload.setEnabled(not self.busy)
        menu.exec(globalPos)

    @Slot()
    def handleRefresh(self):
        self.loadFileList()

    @Slot()
    def handlePlus(self):
        """'+' button: pick files with a dialog and upload them."""

        #Start file dialog
        dialog = QFileDialog(self.page)
        dialog.setFileMode(QFileDialog.FileMode.ExistingFiles)
        dialog.setViewMode(QFileDialog.ViewMode.List)
        fileNames: list[str] = None

        with self._dialogOpen():
            if dialog.exec():
                fileNames = dialog.selectedFiles()

        self.onFilesUpload(fileNames=fileNames)
