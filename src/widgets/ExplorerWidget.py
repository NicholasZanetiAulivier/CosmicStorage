"""Screen 2 (res/ui/explorer.ui): the file explorer.

OVERVIEW
  ExplorerWidget  wraps the loaded QWidget (a plain Python object, not a QWidget subclass).
                  Child widgets are found by Designer objectName: upButton, refreshButton,
                  plusButton, pathEdit, searchEdit, table.
  EventFilter     makes the page accept files dragged in from the OS file manager.
  UploadWorker    QRunnable that uploads files to Telegram on a pool thread.
  WorkerSignals   Qt signal holder so the worker can tell the GUI thread it finished.

UPLOAD FLOW  ("+" button or drag & drop)
  onFilesUpload(paths) -> UploadWorker(paths, currentParent) on self.threadPool
    for each file: stream one part (<= ~2 GB local, 50 MB cloud) -> TelegramManager.sendDocumentPart -> collect FilePart
    after ALL parts of a file are uploaded: DatabaseManager.addFile() stores it atomically
    when the worker ends it emits `finished` -> loadFileList() refreshes the table on the GUI thread

STATE: self.currentParent is the id of the directory being shown (DatabaseManager.ROOT_ID = '/').
Folder navigation / creation / rename / download are not wired to the UI yet (the database
layer already supports them: createDirectory, getPath, getParts, ...).
"""
from PySide6.QtWidgets import QWidget, QLineEdit, QPushButton, QLabel, QFileDialog, QTableWidgetItem, QTableWidget, QAbstractItemView
from PySide6.QtCore import Qt, Slot, QRunnable, QThreadPool, QObject, QEvent, Signal
from PySide6.QtGui import QIcon, QDragEnterEvent, QDragMoveEvent, QDragLeaveEvent, QDropEvent
from core.signals import Signals
from core.logger import getLogger
from widgets.utils import toResPath, formatSize, formatTimestamp
from functools import partial
from services.DatabaseService import DatabaseManager, FilePart
from services.TelegramManager import TelegramManager
from services.BotApiServer import BotApiServer, BotApiError
from time import sleep, perf_counter
from math import ceil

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


class WorkerSignals(QObject):
    """QRunnable is not a QObject, so the worker's Qt signals live on this helper object."""
    finished : Signal = Signal()


class UploadWorker(QRunnable):
    """Uploads files to Telegram and registers them in the database. Runs on a QThreadPool thread.

    Parts are <= TelegramManager.maxPartSize bytes: ~2 GB with the local Bot API server, 50 MB in cloud mode.
    Folders are skipped (not supported yet). If one file fails the error is logged and the
    remaining files are still attempted. Always emits signals.finished at the end, even on failure.
    """

    def __init__(self, files: list[str], parentId: int):
        super().__init__()
        self.files = files          #absolute local paths
        self.parentId = parentId    #id of the destination directory in `nodes`
        self.signals = WorkerSignals()

    @Slot()
    def run(self):
        #Own connections: sqlite3 connections cannot be shared between threads
        db : DatabaseManager = DatabaseManager()
        tg : TelegramManager = TelegramManager()
        started = perf_counter()
        stored = failed = skipped = 0
        try:
            destination = db.getPath(self.parentId)
            uploadLog.info("Upload started: %d item(s) -> %s", len(self.files), destination)

            for number, file in enumerate(self.files, 1):
                path = Path(file)
                if not path.is_file():
                    uploadLog.warning("[%d/%d] Skipped %s: not a regular file (folders are not supported yet)", number, len(self.files), path.name)
                    skipped += 1
                    continue
                try:
                    self._uploadOne(db, tg, path, number)
                    stored += 1
                except Exception:
                    #Parts already sent stay on Telegram but nothing was written to the database
                    uploadLog.exception("[%d/%d] Upload FAILED for %s", number, len(self.files), path.name)
                    failed += 1
        finally:
            del tg
            del db
            uploadLog.info("Upload finished in %.1fs: %d stored, %d failed, %d skipped", perf_counter() - started, stored, failed, skipped)
            self.signals.finished.emit()

    def _uploadOne(self, db: DatabaseManager, tg: TelegramManager, path: Path, number: int):
        """Upload one file part by part, then register it in the database in one transaction.

        The database only learns about the file once ALL parts are on Telegram, so a failed
        upload never leaves a half-uploaded file in the explorer.
        """
        total = path.stat().st_size
        partSize = tg.maxPartSize
        partCount = ceil(total / partSize)
        label = f"[{number}/{len(self.files)}] {path.name}"
        uploadLog.info("%s: %s in %d part(s)", label, formatSize(total), partCount)
        if total == 0:
            uploadLog.warning("%s: file is empty, it will be registered without any parts", label)

        fileStarted = perf_counter()
        parts: list[FilePart] = []
        with open(path, 'rb') as currFile:
            order = 1
            remaining = total
            while remaining > 0:
                size = min(partSize, remaining)     #streamed from disk, never held in memory
                partStarted = perf_counter()
                uploadLog.info("%s: uploading part %d/%d (%s)...", label, order, partCount, formatSize(size))
                res = tg.sendDocumentPart(currFile, size, path.name)
                if res == None:
                    raise RuntimeError(f"Telegram rejected part {order}/{partCount} (see the error above)")
                result = res["result"]
                doc = result["document"]
                parts.append(FilePart(order, doc["file_id"], doc["file_unique_id"], result.get("message_id"), size))
                elapsed = max(perf_counter() - partStarted, 1e-6)
                uploadLog.info("%s: part %d/%d uploaded in %.1fs (%s/s)", label, order, partCount, elapsed, formatSize(int(size / elapsed)))
                remaining -= size
                order += 1

        fileId = db.addFile(self.parentId, path.name, mimetypes.guess_type(path.name)[0], parts)
        uploadLog.info("%s: stored as %s (%.1fs total)", label, db.getPath(fileId), perf_counter() - fileStarted)


class ExplorerWidget:
    """Controller for the explorer screen. See the module docstring for the big picture."""

    #Shared by the GUI thread (class level: created once when this module is imported).
    #Upload workers do NOT use these; they create their own instances.
    db: DatabaseManager = DatabaseManager()
    tg: TelegramManager = TelegramManager()
    
    def __init__(self, explorerPage: QWidget, sendSignal):
        self.sendSignal = sendSignal    #callback: Application.signal

        self.page: QWidget = explorerPage
        self.page.setWindowTitle("Files Explorer")

        #Toolbar widgets (objectNames defined in res/ui/explorer.ui)
        self.upButton: QPushButton = self.page.upButton
        self.upButton.setIcon(QIcon(toResPath("icons/up.png")))
        self.upButton.pressed.connect(self.handleGoUp)
        
        self.refreshButton: QPushButton = self.page.refreshButton
        self.refreshButton.setIcon(QIcon(toResPath("icons/reload.png")))
        self.refreshButton.pressed.connect(self.handleRefresh)

        self.plusButton: QPushButton = self.page.plusButton
        self.plusButton.setIcon(QIcon(toResPath("icons/plus.png")))
        self.plusButton.pressed.connect(self.handlePlus)

        self.pathEdit: QLineEdit = self.page.pathEdit
        self.searchEdit: QLineEdit = self.page.searchEdit
        self.threadPool = QThreadPool()     #runs UploadWorker instances

        self.table : QTableWidget = self.page.table

        self.currentParent = DatabaseManager.ROOT_ID    #directory currently shown
        self.connected = False                          #True once Telegram answered in show()

        #Drag & drop from the OS: the table must not accept drops itself (it would reject file URLs
        #and block the event from reaching the page), so the page gets the drops via an event filter.
        self.table.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.table.setAcceptDrops(False)
        self.table.viewport().setAcceptDrops(False)
        self.page.setAcceptDrops(True)
        self.eventFilter = EventFilter(self.onFilesUpload, self.page)   #keep a reference or it is garbage collected
        self.page.installEventFilter(self.eventFilter)

        self.loadFileList()

    def backupDatabase(self):
        """On shutdown (Application.aboutToQuit, before the local Bot API server stops) the database
        file, the index of everything stored, is uploaded to Telegram as a backup."""
        if not self.connected:
            return
        log.info("Uploading a backup of the database to Telegram...")
        try:
            with open(DatabaseManager.dbPath(), 'rb') as currFile:
                ok = self.tg.sendDocument(currFile, "db.sqlite3") != None
        except Exception as e:
            log.error("Database backup failed (%s)", type(e).__name__)
            ok = False
        log.info("Database backup %s", "uploaded" if ok else "FAILED (see the error above)")

    def onFilesUpload(self, fileNames):
        """Start uploading local files (list of paths) into the directory currently shown."""
        #File read one by one
        if fileNames:
            log.info("Queued %d item(s) for upload into %s", len(fileNames), ExplorerWidget.db.getPath(self.currentParent))
            self.worker = UploadWorker(files=fileNames, parentId = self.currentParent)
            self.worker.signals.finished.connect(self.loadFileList)     #refresh the table when done
            self.threadPool.start(self.worker)

    @Slot()
    def loadFileList(self):
        """(Re)fill the table: search results if the search box has text, else the current directory.

        Each cell stores the node id in Qt.UserRole so later features (open, rename, download)
        can find the database row from a table row.
        """
        search = self.searchEdit.text().strip()
        searching = len(search) > 0
        if searching:
            rows = ExplorerWidget.db.search(search)
            log.debug("Search '%s': %d hit(s)", search, len(rows))
        else:
            rows = ExplorerWidget.db.listChildren(self.currentParent)
            log.debug("Listing directory id %d: %d entrie(s)", self.currentParent, len(rows))

        self.pathEdit.setText(ExplorerWidget.db.getPath(self.currentParent))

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
            flag = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
            if isDir:
                flag |= Qt.ItemFlag.ItemIsDropEnabled
            else:
                flag |= Qt.ItemFlag.ItemIsDragEnabled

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
                self.table.setItem(i, col, item)

        self.table.resizeColumnsToContents()
        self.table.resizeRowsToContents()

    def show(self):
        """Called by Application after the start-up screen. Blocks (up to ~10 s) until Telegram answers."""
        ExplorerWidget.tg.refreshIdentity()     #pick up credentials just entered on the start-up screen
        if BotApiServer.isConfigured():
            log.info("Starting the local Bot API server (2 GB mode)...")
            try:
                BotApiServer.start()
            except BotApiError as e:
                log.error("Local Bot API server unavailable: %s", e)
                raise
        else:
            log.warning("No API ID/Hash saved: using the hosted Bot API (50 MB upload / 20 MB download limit)")
        log.info("Connecting to Telegram...")
        attempts = 100
        while not ExplorerWidget.tg.getAuth():
            if attempts <= 0:
                log.error("Telegram Bot API could not be reached after repeated attempts")
                raise RuntimeError("Telegram Bot API was unable to be accessed")
            sleep(0.1)
            attempts -= 1
        # self.loadFileList()
        log.info("Telegram bot connected")
        self.connected = True
        self.page.show()

    def close(self):
        self.page.setVisible(False)

    @Slot()
    def handleGoUp(self):
        pass    #TODO: navigate to the parent directory (DatabaseManager.getNode(currentParent)["parent_id"])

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

        if dialog.exec():
            fileNames = dialog.selectedFiles()

        self.onFilesUpload(fileNames=fileNames)
