"""Runs a local `telegram-bot-api` server as a child process (local mode: 200 MB parts, no download limit).

WHY: the hosted endpoint https://api.telegram.org limits bots to 50 MB uploads / 20 MB downloads.
The official server (https://github.com/tdlib/telegram-bot-api) started with --local lifts that to
2000 MB per upload and unlimited downloads, and talks to Telegram over MTProto directly.

HOW IT IS USED
  * Credentials: the server needs an api_id / api_hash from https://my.telegram.org (config.ini,
    [TELEGRAM] API_ID / API_HASH, entered on the start-up screen). If they are empty, CosmicStorage
    silently stays in the cloud mode (20 MB parts) -> isConfigured() is False.
    Even with credentials saved, config.ini [TELEGRAM] LOCAL_MODE = false keeps the cloud mode.
  * ExplorerWidget.show() calls BotApiServer.start(); Application stops it on quit.
  * TelegramManager asks BotApiServer.url() for its base URL (http://127.0.0.1:<port>).

THE EXECUTABLE (nothing is compiled at runtime). findExecutable() looks, in order, at:
  1. config.ini [BOTAPI] EXE_PATH
  2. <bundleDir>/bin/   (PyInstaller: --add-binary "bin/telegram-bot-api.exe;bin")
  3. <dataDir>/bin/     (next to the .exe / project root; also where downloads are stored)
  4. PATH
  5. download from config.ini [BOTAPI] DOWNLOAD_URL (a .zip or the .exe itself), saved into <dataDir>/bin/
See docs/LOCAL_BOT_API.md for how to get a binary (the project does not ship one).

SECURITY: api_hash is passed through environment variables, not the command line. Only 127.0.0.1 is bound.
"""
import atexit
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import requests

from core.config import optionalReadConfig, localModeEnabled
from core.logger import getLogger
from core.paths import bundleDir, dataDir

log = getLogger("botapi")

EXE_NAME = "telegram-bot-api.exe" if os.name == "nt" else "telegram-bot-api"


class BotApiError(RuntimeError):
    """The local Bot API server could not be found, downloaded or started."""


class BotApiCancelled(BotApiError):
    """start() / ensureExecutable() was stopped through its `cancel` event (the user pressed Cancel)."""


def _loadWindowsKillOnClose(proc: subprocess.Popen):
    """Windows only: put the child in a job object that kills it when CosmicStorage dies (even on a crash)."""
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("a", "b", "c", "d", "e", "f")]

        class EXT(ctypes.Structure):
            _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

        job = k32.CreateJobObjectW(None, None)
        info = EXT()
        info.Basic.LimitFlags = 0x2000      # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        k32.AssignProcessToJobObject(job, wintypes.HANDLE(int(proc._handle)))
        BotApiServer._job = job             # keep the handle open for the lifetime of the app
    except Exception as e:
        log.debug("Could not create kill-on-close job object (%s); relying on normal shutdown", type(e).__name__)


class BotApiServer:
    """Process-wide singleton (all state is class-level)."""

    _proc: subprocess.Popen | None = None
    _port: int | None = None
    _job = None

    # ---- configuration ----------------------------------------------------------------------
    @staticmethod
    def apiId() -> str:
        return (optionalReadConfig("TELEGRAM", "API_ID") or "").strip()

    @staticmethod
    def apiHash() -> str:
        return (optionalReadConfig("TELEGRAM", "API_HASH") or "").strip()

    @classmethod
    def isConfigured(cls) -> bool:
        """True if local mode is wanted: LOCAL_MODE is not switched off in config.ini AND api_id and api_hash are saved."""
        return localModeEnabled() and bool(cls.apiId()) and bool(cls.apiHash())

    @classmethod
    def isRunning(cls) -> bool:
        return cls._proc is not None and cls._proc.poll() is None

    @classmethod
    def url(cls) -> str:
        return f"http://127.0.0.1:{cls._port}"

    @staticmethod
    def workDir() -> Path:
        return dataDir() / "botapi"

    # ---- finding / downloading the executable ------------------------------------------------
    @staticmethod
    def findExecutable() -> Path | None:
        candidates = []
        custom = optionalReadConfig("BOTAPI", "EXE_PATH")
        if custom:
            candidates.append(Path(custom))
        candidates += [bundleDir() / "bin" / EXE_NAME, dataDir() / "bin" / EXE_NAME]
        for c in candidates:
            if c.is_file():
                return c
        onPath = shutil.which("telegram-bot-api")
        return Path(onPath) if onPath else None

    @staticmethod
    def _download(url: str, cancel: threading.Event | None = None, progress=None) -> Path:
        target = dataDir() / "bin"
        target.mkdir(parents=True, exist_ok=True)
        log.info("Downloading the Bot API server (one time)...")
        tmp = target / "download.tmp"
        with requests.get(url, stream=True, timeout=30) as r:
            r.raise_for_status()
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            with open(tmp, "wb") as f:
                for block in r.iter_content(1024 * 1024):
                    if cancel is not None and cancel.is_set():
                        f.close()
                        tmp.unlink(missing_ok=True)
                        raise BotApiCancelled("Cancelled while downloading the Bot API server.")
                    f.write(block)
                    done += len(block)
                    if progress is not None:
                        progress(done, total)
        if zipfile.is_zipfile(tmp):
            with zipfile.ZipFile(tmp) as z:
                #Flatten: the exe and any DLLs it needs end up directly in bin/
                for member in z.infolist():
                    if member.is_dir():
                        continue
                    with z.open(member) as src, open(target / Path(member.filename).name, "wb") as dst:
                        shutil.copyfileobj(src, dst)
            tmp.unlink()
        else:
            tmp.replace(target / EXE_NAME)
        exe = target / EXE_NAME
        if not exe.is_file():
            raise BotApiError(f"The download did not contain {EXE_NAME}")
        if os.name != "nt":
            exe.chmod(0o755)
        return exe

    @classmethod
    def ensureExecutable(cls, cancel: threading.Event | None = None, progress=None) -> Path:
        """Path of the server program, downloading it first if needed. `progress(bytesDone, bytesTotal)` (total 0 =
        unknown) is called during a download; `cancel` (a threading.Event) stops it with BotApiCancelled."""
        exe = cls.findExecutable()
        if exe:
            return exe
        url = optionalReadConfig("BOTAPI", "DOWNLOAD_URL")
        if url:
            try:
                return cls._download(url, cancel, progress)
            except BotApiCancelled:
                raise
            except Exception as e:
                raise BotApiError(f"Downloading the Bot API server failed ({type(e).__name__}: {e})") from e
        raise BotApiError(
            f"{EXE_NAME} was not found. Put it in '{dataDir() / 'bin'}', bundle it with PyInstaller "
            "(--add-binary), or set [BOTAPI] DOWNLOAD_URL / EXE_PATH in config.ini. See docs/LOCAL_BOT_API.md.")

    # ---- lifecycle ---------------------------------------------------------------------------
    @staticmethod
    def _freePort() -> int:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    @classmethod
    def start(cls, timeout: float = 30.0, cancel: threading.Event | None = None, progress=None) -> None:
        """Start the server if it is not running already; returns once it accepts connections.

        Slow (a download the first time, then up to `timeout` seconds of waiting), so the GUI calls it through
        widgets.BusyDialog.runBusy. Setting `cancel` (a threading.Event) stops it: the server is stopped again
        and BotApiCancelled is raised. `progress` is passed on to ensureExecutable."""
        if cls.isRunning():
            return
        exe = cls.ensureExecutable(cancel, progress)
        work = cls.workDir()
        (work / "tmp").mkdir(parents=True, exist_ok=True)
        configuredPort = optionalReadConfig("BOTAPI", "PORT")
        cls._port = int(configuredPort) if configuredPort and configuredPort.isdigit() else cls._freePort()
        logFile = work / "server.log"

        args = [str(exe), "--local", "--http-ip-address=127.0.0.1", f"--http-port={cls._port}",
                f"--dir={work}", f"--temp-dir={work / 'tmp'}", f"--log={logFile}", "--verbosity=2"]
        env = dict(os.environ, TELEGRAM_API_ID=cls.apiId(), TELEGRAM_API_HASH=cls.apiHash())
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        log.info("Starting local Bot API server on port %d", cls._port)
        try:
            cls._proc = subprocess.Popen(args, env=env, cwd=str(work), creationflags=flags,
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            raise BotApiError(f"Could not launch {exe}: {e}") from e
        atexit.register(cls.stop)
        if os.name == "nt":
            _loadWindowsKillOnClose(cls._proc)

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                cls.stop()
                raise BotApiCancelled("Cancelled while starting the Bot API server.")
            if cls._proc.poll() is not None:
                raise BotApiError(f"The Bot API server exited immediately (code {cls._proc.returncode}). "
                                  f"{cls._logTail(logFile)}")
            try:
                with socket.create_connection(("127.0.0.1", cls._port), timeout=0.5):
                    log.info("Local Bot API server is ready")
                    return
            except OSError:
                time.sleep(0.1)
        cls.stop()
        raise BotApiError(f"The Bot API server did not open its port in {timeout:.0f}s. {cls._logTail(logFile)}")

    #Sub-folders of <work>/<bot>/ where the server caches files it fetched from Telegram (getFile). The folder's other
    #content (td.binlog, the database...) is the server's own state and must never be touched.
    _CACHE_FOLDERS = ("documents", "photos", "videos", "animations", "audios", "voice", "video_notes", "stickers",
                      "thumbnails", "profile_photos", "temp", "passport", "secret")

    @classmethod
    def cleanTempFiles(cls) -> tuple[int, int]:
        """Delete the files the local server cached for downloads, plus its temp folder.

        Returns (files removed, bytes freed). Parts of a finished download are already MOVED out of the cache, so what
        is left here is the debris of failed or cancelled downloads and of uploads. Does nothing in cloud mode (the
        folder does not exist). Safe to call while the server runs; a file that is in use is skipped.
        """
        work = cls.workDir()
        folders = [work / "tmp"]
        if work.is_dir():
            for bot in work.iterdir():
                if bot.is_dir() and bot.name != "tmp":
                    folders += [bot / name for name in cls._CACHE_FOLDERS]
        files = freed = 0
        for folder in folders:
            if not folder.is_dir():
                continue
            for entry in list(folder.iterdir()):
                try:
                    if entry.is_dir() and not entry.is_symlink():
                        for f in entry.rglob("*"):
                            if f.is_file():
                                files += 1
                                freed += f.stat().st_size
                        shutil.rmtree(entry)
                    else:
                        size = entry.stat().st_size
                        entry.unlink()
                        files += 1
                        freed += size
                except OSError as e:
                    log.warning("Could not delete %s (%s)", entry.name, type(e).__name__)
        log.info("Cleaned local Bot API temporary files: %d file(s), %d byte(s)", files, freed)
        return files, freed

    @classmethod
    def removeWorkDir(cls, attempts: int = 5) -> bool:
        """Stop the server if it runs, then delete its whole folder (<dataDir>/botapi): the cache, temp files, log and
        the server's own state (database, binlog). The next start creates it again and logs the bot in afresh.

        Used when the app quits (see Application.shutDown). Returns True if the folder is gone. On Windows a file can stay
        locked for a moment after the process ended, so a failure is retried a few times (0.5 s apart).
        Refuses to touch anything that is not exactly <dataDir>/botapi (e.g. a link)."""
        cls.stop()
        work = cls.workDir()
        if work.name != "botapi" or work.parent != dataDir() or work.is_symlink():
            log.warning("Not deleting %s: it is not the expected Bot API folder", work)
            return False
        for attempt in range(attempts):
            if not work.exists():
                log.info("Deleted the Bot API server folder")
                return True
            try:
                shutil.rmtree(work)
            except FileNotFoundError:
                continue
            except OSError as e:
                log.warning("Could not delete the Bot API server folder yet (%s)", type(e).__name__)
                time.sleep(0.5)
        gone = not work.exists()
        if not gone:
            log.warning("The Bot API server folder was left in place")
        return gone

    @staticmethod
    def _logTail(logFile: Path, lines: int = 5) -> str:
        try:
            text = logFile.read_text(errors="replace").strip().splitlines()[-lines:]
            return "Last log lines: " + " | ".join(text) if text else ""
        except OSError:
            return ""

    @classmethod
    def stop(cls) -> None:
        """Stop the server (waits up to 5 s for it to exit, then kills it). Slow enough that the GUI calls it
        through widgets.BusyDialog.runBusy."""
        proc, cls._proc = cls._proc, None
        if proc is None or proc.poll() is not None:
            return
        log.info("Stopping local Bot API server")
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
