from PySide6.QtWidgets import QWidget, QLineEdit, QPushButton, QLabel, QFileDialog, QTableWidgetItem, QTableWidget, QAbstractItemView
from PySide6.QtCore import Qt, Slot, QRunnable, QThreadPool, QObject, QEvent, Signal
from PySide6.QtGui import QIcon, QDragEnterEvent, QDragMoveEvent, QDragLeaveEvent, QDropEvent
from core.signals import Signals
from widgets.utils import toResPath, formatSize, formatTimestamp
from functools import partial
from services.DatabaseService import DatabaseManager, FilePart
from services.TelegramManager import TelegramManager
from time import sleep
from pathlib import Path
import mimetypes

class EventFilter(QObject):

    def __init__(self, onFiles, parent=None):
        super().__init__(parent)
        self.onFiles = onFiles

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
                event.acceptProposedAction()
                self.onFiles(files)
                return True
        return False


class WorkerSignals(QObject):
    finished : Signal = Signal()

class UploadWorker(QRunnable):

    FILE_PARTS_MAX_SIZE= 50000000

    def __init__(self, files: list[str], parentId: int):
        super().__init__()
        self.files = files
        self.parentId = parentId
        self.signals = WorkerSignals()

    @Slot()
    def run(self):
        #Own connections: sqlite3 connections cannot be shared between threads
        db : DatabaseManager = DatabaseManager()
        tg : TelegramManager = TelegramManager()
        try:
            for file in self.files:
                path = Path(file)
                if not path.is_file():
                    continue

                #Upload every part first; the database only learns about the file once
                #all parts are on Telegram, so a failed upload never leaves a half-file behind.
                parts: list[FilePart] = []
                with open(path, 'rb') as currFile:
                    order = 1
                    while True:
                        chunk = currFile.read(self.FILE_PARTS_MAX_SIZE)
                        if not chunk:
                            break
                        res = tg.sendDocument(chunk)
                        if res == None:
                            raise RuntimeError("Unable to upload file")
                        result = res["result"]
                        doc = result["document"]
                        parts.append(FilePart(order, doc["file_id"], doc["file_unique_id"], result.get("message_id"), len(chunk)))
                        order += 1

                db.addFile(self.parentId, path.name, mimetypes.guess_type(path.name)[0], parts)
        finally:
            del tg
            del db
            self.signals.finished.emit()


class ExplorerWidget:

    db: DatabaseManager = DatabaseManager()
    tg: TelegramManager = TelegramManager()
    
    def __init__(self, explorerPage: QWidget, sendSignal):
        self.sendSignal = sendSignal

        self.page: QWidget = explorerPage
        self.page.setWindowTitle("Files Explorer")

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
        self.threadPool = QThreadPool()

        self.table : QTableWidget = self.page.table

        self.currentParent = DatabaseManager.ROOT_ID

        self.table.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.table.setAcceptDrops(False)
        self.table.viewport().setAcceptDrops(False)
        self.page.setAcceptDrops(True)
        self.eventFilter = EventFilter(self.onFilesUpload, self.page)
        self.page.installEventFilter(self.eventFilter)

        self.loadFileList()

    def __del__(self):
        currFile = open(DatabaseManager.dbPath(), 'rb')
        self.tg.sendDocument(currFile)
        pass

    def onFilesUpload(self, fileNames):
        #File read one by one
        if fileNames:
            self.worker = UploadWorker(files=fileNames, parentId = self.currentParent)
            self.worker.signals.finished.connect(self.loadFileList)
            self.threadPool.start(self.worker)

    @Slot()
    def loadFileList(self):
        search = self.searchEdit.text().strip()
        searching = len(search) > 0
        if searching:
            rows = ExplorerWidget.db.search(search)
        else:
            rows = ExplorerWidget.db.listChildren(self.currentParent)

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
        ExplorerWidget.tg.refreshIdentity()
        attempts = 100
        while not ExplorerWidget.tg.getAuth():
            if attempts <= 0:
                raise RuntimeError("Telegram Bot API was unable to be accessed")
            sleep(0.1)
            attempts -= 1
        # self.loadFileList()
        print("Telegram Bot Connected")
        self.page.show()

    def close(self):
        self.page.setVisible(False)

    @Slot()
    def handleGoUp(self):
        pass

    @Slot()
    def handleRefresh(self):
        self.loadFileList()

    @Slot()
    def handlePlus(self):

        #Start file dialog
        dialog = QFileDialog(self.page)
        dialog.setFileMode(QFileDialog.FileMode.ExistingFiles)
        dialog.setViewMode(QFileDialog.ViewMode.List)
        fileNames: list[str] = None

        if dialog.exec():
            fileNames = dialog.selectedFiles()

        self.onFilesUpload(fileNames=fileNames)
            