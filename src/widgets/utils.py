"""Qt helpers shared by the widgets: .ui loading, res/ paths, display formatting and the part retry helper."""
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QFile, QIODevice
from datetime import datetime
from core.paths import resPath
from core.config import optionalReadConfig

loader:QUiLoader = QUiLoader()

def loadUiFile(source: str, width: int | None = 800, height: int | None = 600, parent=None):
    """Load a Designer .ui file into a QWidget (look children up by objectName, e.g. widget.table).

    NOTE: also locks the window to width x height (setFixedSize), so the screens cannot be resized.
    Pass width=None to keep the size designed in the .ui file instead.
    `parent` is the owner widget (needed for dialogs so they open centred on, and block, their parent).
    `source` must come from toResPath("ui/<name>.ui").
    """
    file = QFile(source)
    if not file.open(QIODevice.ReadOnly):
        raise RuntimeError(f"Cannot open {source}: {file.errorString()}")
    data = loader.load(file, parent)
    file.close()
    if not data:
        raise RuntimeError(loader.errorString())
    if width is not None and height is not None:
        data.setFixedSize(width, height)
    return data


def toResPath(path: str):
    """toResPath("icons/up.png") -> absolute path inside res/, correct in dev and in PyInstaller builds."""
    return resPath(path)


def formatSize(size: int) -> str:
    """Bytes -> '512 B', '3.3 MB' (1024-based)."""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024:
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def describeError(e: BaseException, limit: int = 200) -> str:
    """A short, user-presentable reason for an exception. The bot token is masked in case a message contains it."""
    text = " ".join((e.strerror if isinstance(e, OSError) and e.strerror else str(e)).split()) or type(e).__name__   #no file paths
    token = optionalReadConfig("TELEGRAM", "BOT_TOKEN")
    if token:
        text = text.replace(token, "***")
    if type(e).__name__ not in text and not isinstance(e, (RuntimeError, OSError)):
        text = f"{type(e).__name__}: {text}"
    return text if len(text) <= limit else text[:limit - 1] + "..."


PART_RETRIES = 5            #how often ONE part of a transfer is tried again before the whole file fails
RETRY_BASE_DELAY = 2.0      #seconds before the first retry; doubles every time ...
RETRY_MAX_DELAY = 30.0      #... up to this (2, 4, 8, 16, 30 s = about a minute in total)


def retryPart(action, what: str, log, cancel, cancelledError, retries: int = PART_RETRIES, giveUpOn: tuple = ()):
    """Call `action()` and return its result; if it raises, wait a little and call it again, up to `retries` more times.

    Used for ONE part of an upload or download, so a failure in the last of 100 parts does not throw away
    the 99 that are already done. `action` must be safe to repeat: it has to undo what a half-finished
    attempt left behind (a stream that moved on, a partly written file).
    The last exception is re-raised once the retries are used up, and at once for `giveUpOn` types (errors a
    retry cannot fix, e.g. a wrong encryption key). A cancelled transfer is never retried: while waiting,
    `cancel` (a threading.Event) is watched and `cancelledError` is raised as soon as it is set.
    `what` names the part in the log.
    """
    retry = 0
    while True:
        try:
            return action()
        except Exception as e:
            if cancel.is_set() or isinstance(e, giveUpOn) or retry >= retries:
                raise
            retry += 1
            delay = min(RETRY_BASE_DELAY * 2 ** (retry - 1), RETRY_MAX_DELAY)
            log.warning("%s failed (%s); retry %d/%d in %.0f s", what, describeError(e), retry, retries, delay)
            if cancel.wait(delay):
                raise cancelledError() from e


def formatTimestamp(value: str) -> str:
    """Database timestamps are UTC ISO 8601; show them in the local time zone."""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(value)
