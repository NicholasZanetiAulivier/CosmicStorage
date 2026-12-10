"""Download progress dialog (res/ui/downloadProgress.ui).

Same widgets and behaviour as the upload dialog (see UploadProgressDialog.py); only the wording differs.
`destination` passed to begin() is the local folder the files are saved into.
"""
from PySide6.QtCore import Slot

from widgets.UploadProgressDialog import UploadProgressDialog
from widgets.utils import formatSize


class DownloadProgressDialog(UploadProgressDialog):
    UI_FILE = "ui/downloadProgress.ui"

    def begin(self, worker, total: int, destination: str = ""):
        super().begin(worker, total, destination)
        self.statusLabel.setText("Downloading files...")
        self.noteLabel.setText(f"Saving to: {destination}")

    def _updateCounts(self):
        super()._updateCounts()
        self.successLabel.setText(f"Downloaded: {self.uploaded}")

    def requestCancel(self):
        super().requestCancel()
        if self.running:
            self.noteLabel.setText("Stopping the download. Files already completed are kept.")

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
            self.noteLabel.setText(f"{saved}. First problem: {result.error}")
        else:
            self.statusLabel.setText("Download complete")
            self.noteLabel.setText(saved)
            self.fileBar.setValue(self.fileBar.maximum())
            self.overallBar.setValue(self.overallBar.maximum())
        self.cancelButton.setText("Close")
        self.cancelButton.setEnabled(True)
        self.cancelButton.setFocus()
        self.uploadFinished.emit(result)
