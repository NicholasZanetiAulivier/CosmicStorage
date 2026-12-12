"""Runs Google Drive sync (services/DriveSync.py) inside the GUI: at start-up, every few minutes and on quit.

Network work happens on a pool thread. The database is only replaced on the GUI thread while the user is not
in the middle of something, because folder and file ids can change under the explorer's feet.
Everything here does nothing unless Google Drive is connected (services/GoogleDrive.isConnected).
"""
import threading
from datetime import datetime

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QProgressBar, QPushButton, QVBoxLayout

from core.logger import getLogger
from services import DriveSync, GoogleDrive
from widgets.utils import describeError

log = getLogger("sync")

IDLE_RETRY_MS = 2000
MAX_STALE_PLANS = 3             #the database changed during the download this often in a row: try later


class _Signals(QObject):
    done = Signal(object, object)       #result, exception


class Task(QRunnable):
    """Call `function` on a pool thread and report through signals.done."""

    def __init__(self, function):
        super().__init__()
        self.setAutoDelete(False)       #the owner keeps the reference until done
        self.function = function
        self.signals = _Signals()

    def run(self):
        try:
            result, error = self.function(), None
        except Exception as e:
            result, error = None, e
        self.signals.done.emit(result, error)


class DriveController(QObject):
    statusChanged = Signal(str, bool)       #text, is it a problem
    openUrl = Signal(str)                   #from the sign-in thread: show Google's page
    signInFinished = Signal(object)         #None, or the exception

    def __init__(self, explorer, startUp):
        super().__init__()
        self.explorer = explorer
        self.startUp = startUp
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(1)      #one network step at a time
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.sync)
        self.status, self.problem = "Not synced yet.", False
        self.running = False
        self.again = False                  #sync() was asked for while running
        self.quitting = False
        self.stale = 0
        self.dialog = None                  #the Drive dialog: open, but no obstacle to applying
        self._task = None
        self._plan = None
        self._boot = None                   #the "Syncing..." window at start-up
        self._summary = ""
        self._signIn = None                 #Task while the user is signing in
        self._cancelSignIn = threading.Event()

    # ---- signing in -------------------------------------------------------------------------------

    @property
    def signingIn(self) -> bool:
        return self._signIn is not None

    def signIn(self, clientId: str, clientSecret: str):
        if self._signIn is not None:
            return
        self._cancelSignIn.clear()
        self._signIn = Task(lambda: GoogleDrive.authorize(clientId, clientSecret, self.openUrl.emit, self._cancelSignIn))
        self._signIn.signals.done.connect(self._signedIn, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(self._signIn)

    def cancelSignIn(self):
        self._cancelSignIn.set()

    @Slot(object, object)
    def _signedIn(self, _, error):
        self._signIn = None
        if error is None:
            self.start()
            self.sync()
        else:
            log.warning("Google sign-in failed: %s", describeError(error))
        self.signInFinished.emit(error)

    # ---- running a sync ---------------------------------------------------------------------------

    def start(self):
        """Begin the periodic syncs."""
        self.timer.start(GoogleDrive.syncInterval() * 60_000)

    def bootSync(self):
        """Before the first screen: pull from the Drive. The user can skip waiting for it."""
        if GoogleDrive.isConnected():
            dialog = QDialog()
            dialog.setWindowTitle("CosmicStorage")
            layout = QVBoxLayout(dialog)
            layout.addWidget(QLabel("Syncing with Google Drive..."))
            bar = QProgressBar()
            bar.setRange(0, 0)              #indeterminate: shows that something is going on
            bar.setTextVisible(False)
            layout.addWidget(bar)
            skip = QPushButton("Skip")
            skip.clicked.connect(dialog.reject)
            layout.addWidget(skip)
            self._boot = dialog
            #No other window exists yet: closing this one must not count as closing the app
            app = QApplication.instance()
            app.setQuitOnLastWindowClosed(False)
            self.sync()
            if self.running:
                dialog.exec()               #closed by _finish(), or by Skip (the sync then goes on behind)
            self._boot = None
            app.setQuitOnLastWindowClosed(True)
        self.start()

    @Slot()
    def sync(self):
        if not GoogleDrive.isConnected() or self.quitting:
            return
        if self.running:
            self.again = True
            return
        self.running, self.stale = True, 0
        self._setStatus("Syncing...")
        self._run(DriveSync.prepare, self._prepared)

    def _run(self, function, slot):
        self._task = Task(function)         #kept referenced until it reports back
        self._task.signals.done.connect(slot, Qt.ConnectionType.QueuedConnection)
        self.pool.start(self._task)

    @Slot(object, object)
    def _prepared(self, plan, error):
        if error is not None:
            self._finish(error=error)
            return
        self._plan = plan
        self._applyWhenIdle()

    def _isIdle(self) -> bool:
        modal = QApplication.activeModalWidget()
        return (not self.explorer.busy and self.explorer.renamingId is None and not self.explorer.inDialog
                and modal in (None, self.dialog, self._boot) and QApplication.activePopupWidget() is None
                and QApplication.mouseButtons() == Qt.MouseButton.NoButton)

    @Slot()
    def _applyWhenIdle(self):
        if self.quitting or self._plan is None:
            return
        if not self._isIdle():
            QTimer.singleShot(IDLE_RETRY_MS, self._applyWhenIdle)
            return
        plan, self._plan = self._plan, None
        try:
            if not self._apply(plan):
                self.stale += 1
                if self.stale >= MAX_STALE_PLANS:
                    raise GoogleDrive.DriveError("The file list kept changing; will try again later.")
                self._run(DriveSync.prepare, self._prepared)
                return
        except Exception as e:
            self._finish(error=e)
            return
        self._summary = plan.summary
        self._run(DriveSync.publish, self._published)
        if self._boot is not None:          #the pull is done: do not make the user wait for the upload
            self._boot.accept()

    @Slot(object, object)
    def _published(self, _, error):
        self._finish(self._summary, error)

    def _apply(self, plan) -> bool:
        path = self.explorer.currentPath() if plan.tree is not None else None
        if not DriveSync.apply(plan):
            return False
        if plan.tree is not None:
            self.explorer.reloadAfterSync(path)
        if plan.settings:
            self.startUp.loadSettings()
        return True

    def _finish(self, summary: str = "", error: Exception | None = None):
        self.running = False
        if error is not None:
            log.warning("Google Drive sync failed: %s", describeError(error))
            self._setStatus(f"Sync failed: {describeError(error, 300)}", problem=True)
        else:
            log.info("Google Drive sync done. %s", summary)
            self._setStatus(f"{summary} (synced {datetime.now():%H:%M})")
        if self._boot is not None:
            self._boot.accept()
        if self.again:
            self.again = False
            QTimer.singleShot(0, self.sync)

    def _setStatus(self, text: str, problem: bool = False):
        self.status, self.problem = text, problem
        self.statusChanged.emit(text, problem)

    def beginQuit(self):
        """Application.aboutToQuit, on the GUI thread: stop everything that belongs to the event loop (the timer,
        the sign-in). Then syncOnQuit() does the slow part and may run on another thread."""
        self.quitting = True
        self.timer.stop()
        self.cancelSignIn()

    def hasQuitWork(self) -> bool:
        """True if syncOnQuit() has anything to do (so the caller knows whether to show a busy window)."""
        return GoogleDrive.isConnected()

    def syncOnQuit(self):
        """One last sync while quitting. Blocks until done, so call it through runBusy (see Application.shutDown);
        beginQuit() must have been called, on the GUI thread, first."""
        self.quitting = True
        self.pool.waitForDone()
        self._plan = None
        if not GoogleDrive.isConnected():
            return
        log.info("Backing up to Google Drive before quitting...")
        try:
            log.info("%s", DriveSync.syncNow())
        except Exception as e:
            log.error("Google Drive backup failed: %s", describeError(e))
