"""Upload progress dialog (res/ui/uploadProgress.ui), shown while files are being uploaded.

OVERVIEW
  UploadProgressDialog  wraps the loaded QDialog (look-ups by Designer objectName: statusLabel,
                        overallLabel, overallProgressBar, currentFileLabel, fileProgressBar,
                        fileDetailLabel, successLabel, failedLabel, noteLabel, cancelButton).
                        It is a QObject so that the UploadWorker's signals (emitted on a pool thread)
                        are delivered to its @Slot methods on the GUI thread.
  _CloseGuard           stops Esc / the window's X from closing the dialog while an upload runs
                        (they ask for a cancel instead).

FLOW
  begin(worker, total, destination) -> resets the widgets, connects the worker's signals, opens the dialog
                           (modal: the explorer behind it cannot be used).
  worker signals        -> fileStarted / fileProgress / fileWaiting / fileDone / committing / finished update the widgets.

HONEST PROGRESS (local Bot API mode)
  Bytes reach the local server in a blink; the real upload to Telegram is not reported by it. So the
  file bar only moves when Telegram CONFIRMS a part. While a part is in flight (fileWaiting) the bar is
  busy/indeterminate and a label ticks the elapsed time, instead of showing a fake fast percentage.
  Cancel button         -> worker.cancel(); the worker stops and NOTHING is written to the database.
  finished              -> the dialog stays open with a summary; the button becomes "Close".
  Close                 -> `closed` is emitted and the explorer lets the user upload again.

FAILED FILES  showFailures() fills failedList (File / Problem) and shows retryButton; clicking it emits retryRequested
                        with the failures and the explorer starts a worker for just those (begin() then resets the dialog).

Signals of this class are always emitted on the GUI thread, so the explorer may connect plain methods.
"""
from time import perf_counter

from PySide6.QtCore import QObject, QEvent, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QDialog, QLabel, QProgressBar, QPushButton, QTreeWidget, QTreeWidgetItem, QWidget

from core.logger import getLogger
from widgets.utils import loadUiFile, toResPath, formatSize

log = getLogger("ui")

FILE_BAR_STEPS = 1000       #fileProgressBar runs 0..1000 (a 2 GB file would overflow an int in bytes)


class _CloseGuard(QObject):
    """Event filter on the dialog: while `isRunning()`, Esc and the close button become a cancel request."""

    def __init__(self, isRunning, onCancel, parent=None):
        super().__init__(parent)
        self.isRunning = isRunning
        self.onCancel = onCancel

    def eventFilter(self, obj, event: QEvent):
        if not self.isRunning():
            return False
        t = event.type()
        if t == QEvent.Type.Close:
            event.ignore()
            self.onCancel()
            return True
        if t == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.onCancel()
            return True
        return False


class UploadProgressDialog(QObject):
    UI_FILE = "ui/uploadProgress.ui"            #DownloadProgressDialog swaps this
    uploadFinished: Signal = Signal(object)     #the worker's UploadResult, once the upload ended (any way)
    closed: Signal = Signal()                   #the user dismissed the dialog after it finished
    retryRequested: Signal = Signal(object)     #list of the failures (UploadFailure / DownloadFailure) to try again

    def __init__(self, parentPage: QWidget):
        super().__init__(parentPage)
        self.dialog: QDialog = loadUiFile(toResPath(self.UI_FILE), None, None, parentPage)   #size comes from the .ui (edit it in Designer)
        d = self.dialog
        d.setFixedSize(d.size())
        self.baseHeight = d.height()        #without the list of failed files, which makes the dialog taller (see showFailures)
        self.statusLabel: QLabel = d.statusLabel
        self.overallLabel: QLabel = d.overallLabel
        self.overallBar: QProgressBar = d.overallProgressBar
        self.currentFileLabel: QLabel = d.currentFileLabel
        self.fileBar: QProgressBar = d.fileProgressBar
        self.fileDetailLabel: QLabel = d.fileDetailLabel
        self.successLabel: QLabel = d.successLabel
        self.failedLabel: QLabel = d.failedLabel
        self.noteLabel: QLabel = d.noteLabel
        self.cancelButton: QPushButton = d.cancelButton
        self.failedList: QTreeWidget = d.failedList         #files that failed (hidden while there are none) ...
        self.retryButton: QPushButton = d.retryButton       #... and the button that tries them again
        self.failures: list = []

        self.worker = None
        self.destination = "/"
        self.running = False
        self.total = 0          #files in this batch
        self.processed = 0      #files finished, successfully or not
        self.uploaded = 0
        self.failed = 0
        self.fileTotal = 0
        self.fileStart = 0.0
        self.waiting = None         #(confirmed, total, part, partCount, startedAt) while a part is in flight
        self.waitTimer = QTimer(self)
        self.waitTimer.setInterval(500)
        self.waitTimer.timeout.connect(self.onWaitTick)

        self.cancelButton.clicked.connect(self.onButton)
        self.retryButton.clicked.connect(self.onRetry)
        d.finished.connect(self.onDialogFinished)       #accept()/reject()/close
        self.guard = _CloseGuard(lambda: self.running, self.requestCancel, d)   #keep a reference
        d.installEventFilter(self.guard)

    # ------------------------------------------------------------------ control

    def begin(self, worker, total: int, destination: str = "/"):
        """Reset the dialog for a new batch, hook it to `worker` and open it (non-blocking, modal).

        `destination` is the explorer path the files are being saved into, shown while uploading and in the summary."""
        self.worker = worker
        self.destination = destination
        self.running = True
        self.total = max(total, 0)
        self.processed = self.uploaded = self.failed = 0

        self.hideFailures()
        self.statusLabel.setText("Uploading files...")
        self.noteLabel.setText(f"Saving into: {self.destination}")
        self.overallBar.setRange(0, max(self.total, 1))
        self.overallBar.setValue(0)
        self._stopWaiting()
        self.fileBar.setValue(0)
        self.currentFileLabel.setText("Current file: -")
        self.currentFileLabel.setToolTip("")
        self.fileDetailLabel.setText("")
        self._updateCounts()
        self.cancelButton.setText("Cancel")
        self.cancelButton.setEnabled(True)

        s = worker.signals
        s.scanned.connect(self.onScanned)
        s.fileStarted.connect(self.onFileStarted)
        s.fileProgress.connect(self.onFileProgress)
        s.fileWaiting.connect(self.onFileWaiting)
        s.fileDone.connect(self.onFileDone)
        s.committing.connect(self.onCommitting)
        s.finished.connect(self.onFinished)

        self.dialog.open()

    def requestCancel(self):
        """Ask the worker to stop. Nothing of this batch will be added to the database."""
        if not self.running or not self.cancelButton.isEnabled():
            return
        log.info("Upload cancel requested by the user")
        self.cancelButton.setEnabled(False)
        self.statusLabel.setText("Cancelling...")
        self.noteLabel.setText("Stopping the upload. Nothing will be added.")
        self.worker.cancel()

    def hideFailures(self):
        self.failures = []
        self.failedList.clear()
        self.failedList.setVisible(False)
        self.retryButton.setVisible(False)
        self.dialog.setFixedSize(self.dialog.width(), self.baseHeight)

    def showFailures(self, failures: list):
        """List the files that failed (each has .label and .reason) and offer to try them again."""
        if not failures:
            return
        self.failures = list(failures)
        self.failedList.clear()
        for f in self.failures:
            item = QTreeWidgetItem([f.label, f.reason])
            item.setToolTip(0, f.label)
            item.setToolTip(1, f.reason)
            self.failedList.addTopLevelItem(item)
        self.failedList.setColumnWidth(0, 250)
        self.failedList.setVisible(True)
        self.retryButton.setText(f"Retry failed ({len(self.failures)})")
        self.retryButton.setEnabled(True)
        self.retryButton.setVisible(True)
        d = self.dialog
        d.setFixedSize(d.width(), self.baseHeight + self.failedList.minimumHeight() + d.layout().spacing())

    @Slot()
    def onRetry(self):
        """Ask the explorer to run the failed items again (it calls begin() with a new worker, which resets this dialog)."""
        if self.running or not self.failures:
            return
        self.retryButton.setEnabled(False)
        log.info("Retry of %d failed item(s) requested by the user", len(self.failures))
        self.retryRequested.emit(list(self.failures))

    @Slot()
    def onButton(self):
        if self.running:
            self.requestCancel()
        else:
            self.dialog.accept()        #-> onDialogFinished

    @Slot(int)
    def onDialogFinished(self, _code: int):
        if not self.running:
            self.closed.emit()

    # --------------------------------------------------------- worker -> widgets

    def _stopWaiting(self):
        """Leave the busy state: the bar is determinate (0..FILE_BAR_STEPS) again."""
        self.waiting = None
        self.waitTimer.stop()
        self.fileBar.setRange(0, FILE_BAR_STEPS)

    def _updateCounts(self):
        self.overallLabel.setText(f"Files processed: {self.processed} / {self.total}")
        self.overallBar.setValue(min(self.processed, self.overallBar.maximum()))
        self.successLabel.setText(f"Uploaded: {self.uploaded}")
        self.failedLabel.setText(f"Failed: {self.failed}")

    @Slot(int)
    def onScanned(self, total: int):
        """Dropped folders were opened: `total` is now the real number of files."""
        self.total = total
        self.overallBar.setRange(0, max(total, 1))
        self._updateCounts()

    @Slot(int, int, str, object)
    def onFileStarted(self, number: int, total: int, name: str, size):
        self._stopWaiting()
        self.fileTotal = int(size)
        self.fileStart = perf_counter()
        width = max(self.currentFileLabel.width(), 200)
        text = f"Current file ({number}/{total}): {name}"
        self.currentFileLabel.setText(QFontMetrics(self.currentFileLabel.font()).elidedText(text, Qt.TextElideMode.ElideMiddle, width))
        self.currentFileLabel.setToolTip(name)
        self.fileBar.setValue(0)
        self.fileDetailLabel.setText(f"0 B / {formatSize(self.fileTotal)}")

    @Slot(object, object)
    def onFileProgress(self, sent, total):
        self._stopWaiting()
        sent, total = int(sent), int(total)
        self.fileBar.setValue(FILE_BAR_STEPS if total <= 0 else min(FILE_BAR_STEPS, sent * FILE_BAR_STEPS // total))
        elapsed = perf_counter() - self.fileStart
        speed = f"  ({formatSize(int(sent / elapsed))}/s)" if elapsed > 0.5 and sent > 0 else ""
        self.fileDetailLabel.setText(f"{formatSize(sent)} / {formatSize(total)}{speed}")

    @Slot(object, object, int, int)
    def onFileWaiting(self, confirmed, total, part: int, partCount: int):
        """A part is with the local Bot API server, which uploads it to Telegram without reporting progress."""
        self.waiting = (int(confirmed), int(total), part, partCount, perf_counter())
        self.fileBar.setRange(0, 0)         #busy indicator
        self.onWaitTick()
        self.waitTimer.start()

    @Slot()
    def onWaitTick(self):
        if self.waiting is None:
            return
        confirmed, total, part, partCount, since = self.waiting
        secs = int(perf_counter() - since)
        part_text = f"part {part}/{partCount}" if partCount > 1 else "file"
        self.fileDetailLabel.setText(
            f"Uploading {part_text} to Telegram ({secs // 60}:{secs % 60:02d}). "
            f"Confirmed: {formatSize(confirmed)} / {formatSize(total)}")

    @Slot(int, bool)
    def onFileDone(self, number: int, ok: bool):
        self._stopWaiting()
        self.processed += 1
        if ok:
            self.uploaded += 1
            self.fileBar.setValue(FILE_BAR_STEPS)
        else:
            self.failed += 1
        self._updateCounts()

    @Slot()
    def onCommitting(self):
        #From here the worker writes to the database (milliseconds); it can no longer be cancelled.
        self._stopWaiting()
        self.cancelButton.setEnabled(False)
        self.statusLabel.setText("Saving to the database...")

    @Slot(object)
    def onFinished(self, result):
        """`result` is the worker's UploadResult: stored, folders, failed, discarded, cancelled, error."""
        self.running = False
        self._stopWaiting()
        self.uploaded = result.stored
        self.failed = result.failed
        self.processed = min(self.processed, self.total)
        self._updateCounts()

        if result.cancelled:
            self.statusLabel.setText("Upload cancelled")
            note = "Nothing was added to the database."
            if result.discarded:
                note += f" {result.discarded} file(s) that had already been sent were discarded."
            self.noteLabel.setText(note)
        elif result.error:
            self.statusLabel.setText("Upload failed")
            self.noteLabel.setText(f"Nothing was added to the database: {result.error}")
        elif result.failed:
            self.statusLabel.setText("Upload finished with errors")
            self.noteLabel.setText(f"{result.stored} file(s) saved into {self.destination}. "
                                   f"{result.failed} item(s) could not be uploaded: see the list below.")
        else:
            self.statusLabel.setText("Upload complete")
            folders = f" in {result.folders} folder(s)" if result.folders else ""
            self.noteLabel.setText(f"{result.stored} file(s){folders} uploaded and saved into {self.destination}")
            self.fileBar.setValue(FILE_BAR_STEPS)
            self.overallBar.setValue(self.overallBar.maximum())

        self.showFailures(result.failures)
        self.cancelButton.setText("Close")
        self.cancelButton.setEnabled(True)
        self.cancelButton.setFocus()
        self.uploadFinished.emit(result)
