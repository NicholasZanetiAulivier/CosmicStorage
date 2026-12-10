"""Download progress dialog (res/ui/downloadProgress.ui).

Same widgets and behaviour as the upload dialog (see UploadProgressDialog.py); only the wording differs.
`destination` passed to begin() is the local folder the files are saved into.
"""
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot
from PySide6.QtWidgets import QPushButton

from core.logger import getLogger
from services.BotApiServer import BotApiServer
from services.TelegramManager import TelegramManager
from widgets.UploadProgressDialog import UploadProgressDialog, FILE_BAR_STEPS
from widgets.utils import formatSize

log = getLogger("ui")


class _CleanSignals(QObject):
    done: Signal = Signal(int, int)     #files removed, bytes freed
    failed: Signal = Signal(str)


class _CleanTask(QRunnable):
    """Deletes the local Bot API server's temporary files off the GUI thread (a cache can hold GBs)."""

    def __init__(self):
        super().__init__()
        self.signals = _CleanSignals()

    @Slot()
    def run(self):
        try:
            self.signals.done.emit(*BotApiServer.cleanTempFiles())
        except Exception as e:
            log.exception("Cleaning the local Bot API temporary files failed")
            self.signals.failed.emit(type(e).__name__)


class DownloadProgressDialog(UploadProgressDialog):
    UI_FILE = "ui/downloadProgress.ui"

    def __init__(self, parentPage):
        super().__init__(parentPage)
        self.cleanButton: QPushButton = self.dialog.cleanButton
        self.cleanButton.clicked.connect(self.onClean)
        self._cleaning = None       #keeps the running _CleanTask (and its signals) alive

    def begin(self, worker, total: int, destination: str = ""):
        super().begin(worker, total, destination)
        worker.signals.fileVerifying.connect(self.onFileVerifying)
        self.cleanButton.setVisible(False)
        self.cleanButton.setEnabled(True)
        self.statusLabel.setText("Downloading files...")
        self.noteLabel.setText(f"Saving to: {destination}")

    def _updateCounts(self):
        super()._updateCounts()
        self.successLabel.setText(f"Downloaded: {self.uploaded}")

    def requestCancel(self):
        super().requestCancel()
        if self.running:
            self.noteLabel.setText("Stopping the download. Files already completed are kept.")

    @Slot(object, object)
    def onFileVerifying(self, done, total):
        """All parts are here: the file bar starts over while the checksum is computed."""
        self._stopWaiting()
        done, total = int(done), int(total)
        self.fileBar.setValue(FILE_BAR_STEPS if total <= 0 else min(FILE_BAR_STEPS, done * FILE_BAR_STEPS // total))
        self.fileDetailLabel.setText(f"Verifying checksum: {formatSize(done)} / {formatSize(total)}")

    @Slot()
    def onWaitTick(self):
        if self.waiting is None:
            return
        done, total, part, partCount, since = self.waiting
        from time import perf_counter
        secs = int(perf_counter() - since)
        what = f"part {part}/{partCount}" if partCount > 1 else "file"
        self.fileDetailLabel.setText(f"Fetching {what} from Telegram ({secs // 60}:{secs % 60:02d}). "
                                     f"Done: {formatSize(done)} / {formatSize(total)}")

    @Slot(object)
    def onFinished(self, result):
        """`result` is the worker's DownloadResult."""
        self.running = False
        self._stopWaiting()
        self.uploaded, self.failed = result.saved, result.failed
        self._updateCounts()
        saved = f"{result.saved} file(s) saved to {self.destination}"
        if result.cancelled:
            self.statusLabel.setText("Download cancelled")
            self.noteLabel.setText(f"{saved} before cancelling.")
        elif result.failed:
            self.statusLabel.setText("Download finished with errors")
            self.noteLabel.setText(f"{saved}. {result.failed} item(s) failed: see the list below." if result.failures
                                   else f"{saved}. First problem: {result.error}")
        else:
            self.statusLabel.setText("Download complete")
            self.noteLabel.setText(saved)
            self.fileBar.setValue(self.fileBar.maximum())
            self.overallBar.setValue(self.overallBar.maximum())
        #The button only makes sense in local mode: that is where the Bot API server caches what it fetched.
        self.showFailures(result.failures)
        self.cleanButton.setVisible(TelegramManager().isLocal)
        self.cleanButton.setText("Clean temp files")
        self.cleanButton.setEnabled(True)
        self.cancelButton.setText("Close")
        self.cancelButton.setEnabled(True)
        self.cancelButton.setFocus()
        self.uploadFinished.emit(result)

    @Slot()
    def onClean(self):
        """Delete the local server's temporary files (leftovers of failed/cancelled downloads, upload temp data)."""
        if self.running or self._cleaning is not None:
            return
        self.cleanButton.setEnabled(False)
        self.cleanButton.setText("Cleaning...")
        task = _CleanTask()
        task.signals.done.connect(self.onCleaned)
        task.signals.failed.connect(self.onCleanFailed)
        self._cleaning = task
        QThreadPool.globalInstance().start(task)

    @Slot(int, int)
    def onCleaned(self, files: int, freed: int):
        self._cleaning = None
        self.cleanButton.setText("Cleaned")
        self.noteLabel.setText("Temporary files deleted: nothing to clean." if files == 0
                               else f"Temporary files deleted: {files} file(s), {formatSize(freed)} freed.")

    @Slot(str)
    def onCleanFailed(self, reason: str):
        self._cleaning = None
        self.cleanButton.setText("Clean temp files")
        self.cleanButton.setEnabled(True)
        self.noteLabel.setText(f"Could not clean the temporary files ({reason}). See the log for details.")
