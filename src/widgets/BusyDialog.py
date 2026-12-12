"""A "please wait" window for work that would otherwise freeze the explorer: runBusy().

WHY: Qt draws and answers the mouse on the GUI thread. A call that takes seconds there (starting the local Bot API
server, a big move or delete, an export...) makes the window "Not responding". runBusy() moves such a call to a pool
thread, keeps the event loop running (so the window repaints and the progress bar animates) and shows a small
modal dialog with an indeterminate progress bar until the call is done.

USE
    result = runBusy(lambda: BotApiServer.stop(), "Stopping the local Bot API server...", parent=page)

  * It looks like a normal blocking call: it returns what `function` returned, or raises what it raised.
  * `function` runs on ANOTHER thread: no Qt widgets in it, and no GUI-thread sqlite3 connection (create a
    DatabaseManager() inside it, see the conventions in __main__.py).
  * The dialog only appears if the call lasts longer than `delay` seconds, so quick calls do not flash a window.
    While it has not appeared yet, clicks and key presses are swallowed, so nothing can start in the meantime.
  * From inside `function`:  setBusyMessage("next step...")  changes the text,  busyCancelEvent()  is the
    threading.Event that Cancel sets (only with cancellable=True; `function` must watch it and stop by itself).
  * isBusyActive() is True while any runBusy() call is waiting (ExplorerWidget.busy includes it, so the Google
    Drive sync does not replace the file list under a running operation).
  * Nested calls (runBusy inside a function run by runBusy) just run the inner function directly.
"""
import threading

from PySide6.QtCore import QEvent, QEventLoop, QObject, QRunnable, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget

from core.logger import getLogger

log = getLogger("ui")

SHOW_DELAY = 0.3        #seconds before the dialog appears; shorter calls never show one

_pool: QThreadPool | None = None
_current: "_Job | None" = None      #the job being waited for (at most one: nested calls run directly)
_depth = 0                          #GUI thread: runBusy() calls waiting right now


def isBusyActive() -> bool:
    """True while a runBusy() call is waiting for its function (GUI thread)."""
    return _depth > 0


def setBusyMessage(text: str):
    """Change the dialog's text. Call it from the function that runBusy() runs; safe from any thread."""
    job = _current
    if job is not None:
        job.signals.message.emit(text)


def busyCancelEvent() -> threading.Event:
    """The event that the dialog's Cancel button sets. Call it from the function that runBusy() runs.
    (Never set when the call was not made with cancellable=True.)"""
    job = _current
    return job.cancel if job is not None else threading.Event()


class BusyDialog(QDialog):
    """Modal message + indeterminate progress bar (+ Cancel). Cannot be closed by the user, except by Cancel."""

    def __init__(self, message: str, detail: str = "", parent: QWidget | None = None, onCancel=None):
        super().__init__(parent)
        self.setWindowTitle("CosmicStorage")
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(380)
        self._onCancel = onCancel
        self._finished = False

        self.messageLabel = QLabel(message)
        self.messageLabel.setWordWrap(True)
        font = self.messageLabel.font()
        font.setBold(True)
        self.messageLabel.setFont(font)

        self.bar = QProgressBar()
        self.bar.setRange(0, 0)             #0..0 = indeterminate: the bar keeps moving
        self.bar.setTextVisible(False)

        layout = QVBoxLayout(self)
        layout.addWidget(self.messageLabel)
        layout.addWidget(self.bar)
        self.detailLabel = QLabel(detail)
        self.detailLabel.setWordWrap(True)
        self.detailLabel.setEnabled(False)  #greyed text: secondary information
        self.detailLabel.setVisible(bool(detail))
        layout.addWidget(self.detailLabel)

        self.cancelButton = None
        if onCancel is not None:
            self.cancelButton = QPushButton("Cancel")
            self.cancelButton.clicked.connect(self.requestCancel)
            row = QHBoxLayout()
            row.addStretch()
            row.addWidget(self.cancelButton)
            layout.addLayout(row)

    @Slot(str)
    def setMessage(self, text: str):
        self.messageLabel.setText(text)

    @Slot()
    def requestCancel(self):
        if self._onCancel is not None and self.cancelButton is not None and self.cancelButton.isEnabled():
            self.cancelButton.setEnabled(False)
            self.cancelButton.setText("Cancelling...")
            self._onCancel()

    def finish(self):
        """The work is over: allow closing, and close."""
        self._finished = True
        self.close()

    def reject(self):                       #Esc
        if self._finished:
            super().reject()
        else:
            self.requestCancel()            #does nothing without a Cancel button

    def closeEvent(self, event):
        if self._finished:
            super().closeEvent(event)
        else:
            event.ignore()


class _InputBlocker(QObject):
    """Application-wide event filter: swallows mouse / keyboard events for every widget outside `allowed`.

    Active from the start of runBusy() until its end, so that during the short time before the dialog appears
    (and its modality takes over) the user cannot start a second action."""

    _TYPES = {QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick,
              QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.Wheel, QEvent.Type.ContextMenu,
              QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop}

    def __init__(self, allowed: QWidget):
        super().__init__()
        self.allowed = allowed

    def eventFilter(self, obj, event):
        if event.type() in self._TYPES and isinstance(obj, QWidget):
            return obj.window() is not self.allowed
        return False


class _JobSignals(QObject):
    done = Signal()
    message = Signal(str)


class _Job(QRunnable):
    def __init__(self, function):
        super().__init__()
        self.setAutoDelete(False)           #runBusy() keeps the reference until it has read the outcome
        self.function = function
        self.signals = _JobSignals()
        self.cancel = threading.Event()
        self.result = None
        self.error: BaseException | None = None

    def run(self):
        try:
            self.result = self.function()
        except BaseException as e:          #re-raised on the GUI thread by runBusy()
            self.error = e
        finally:
            self.signals.done.emit()


def _threadPool() -> QThreadPool:
    global _pool
    if _pool is None:
        _pool = QThreadPool()               #own pool: never queued behind the long sign-in task of the global one
        _pool.setMaxThreadCount(4)
    return _pool


def runBusy(function, message: str, parent: QWidget | None = None, *, detail: str = "",
            cancellable: bool = False, delay: float | None = None):
    """Run `function()` on a pool thread while a busy dialog keeps the user informed; return / raise like a plain call.

    `parent` is the window the dialog is centred on and blocks (None: a free-standing dialog, e.g. while quitting).
    With cancellable=True the dialog shows a Cancel button, appears at once (unless `delay` is given), and the
    function is expected to watch busyCancelEvent(). See the module docstring for the rules for `function`.
    """
    global _current, _depth
    if _depth > 0 or QApplication.instance() is None:
        return function()                   #nested (or no GUI): run it right here

    job = _Job(function)
    dialog = BusyDialog(message, detail, parent, job.cancel.set if cancellable else None)
    blocker = _InputBlocker(dialog)
    loop = QEventLoop()
    job.signals.done.connect(loop.quit, Qt.ConnectionType.QueuedConnection)
    job.signals.message.connect(dialog.setMessage, Qt.ConnectionType.QueuedConnection)
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(dialog.show)
    wait = (0.0 if cancellable else SHOW_DELAY) if delay is None else delay

    _current, _depth = job, _depth + 1
    QApplication.instance().installEventFilter(blocker)
    try:
        timer.start(int(wait * 1000))
        _threadPool().start(job)
        loop.exec()
    finally:
        timer.stop()
        QApplication.instance().removeEventFilter(blocker)
        _current, _depth = None, _depth - 1
        dialog.finish()
        dialog.deleteLater()
    if job.error is not None:
        raise job.error
    return job.result
