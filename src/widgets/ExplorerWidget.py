from PySide6.QtWidgets import QWidget, QLineEdit, QPushButton, QLabel, QFileDialog, QTableWidgetItem, QTableWidget
from PySide6.QtCore import Qt, Slot, QRunnable, QThreadPool
from PySide6.QtGui import QIcon
from core.signals import Signals
from widgets.utils import toResPath
from functools import partial
from services.DatabaseService import DatabaseManager
from services.TelegramManager import TelegramManager
from time import sleep
from os.path import getsize
from pathlib import Path
from datetime import datetime

class UploadWorker(QRunnable):
    FILE_PARTS_MAX_SIZE= 50000000

    def __init__(self, files: list[str], parentId, layer):
        super().__init__()
        self.files = files
        self.parentId = parentId
        self.layer = layer
        print(files, parentId, layer)

    @Slot()
    def run(self):
        self.db : DatabaseManager = DatabaseManager()
        self.tg : TelegramManager = TelegramManager()
        for file in self.files:
            currFile = open(file, 'rb')
            currSize = getsize(file)
            currName = Path(file).name
            print(currName, currSize)
            #TODO FIX THIS
            newFileId = self.db.runQuery(
                """
                INSERT INTO files(name, layer, parent_id, created_at, is_directory) VALUES (?,?,?,?,?) RETURNING rowid
                """,
                [currName, self.layer, self.parentId, datetime.now(), False]
            )[0][0]
            
            currSize
            order = 1
            while currSize > 0:
                part = currFile.read(self.FILE_PARTS_MAX_SIZE)
                currSize -= self.FILE_PARTS_MAX_SIZE
                res = self.tg.sendDocument(part)
                if res == None:
                    raise RuntimeError("Unable to upload file")

                doc = res["result"]["document"]

                self.db.runQuery(
                    """
                    INSERT INTO file_parts(file_id, part_id, part_unique_id, size_bytes, part_order) 
                    VALUES(?,?,?,?,?)
                    """,
                    [newFileId, doc["file_id"], doc["file_unique_id"], doc["file_size"], order]
                )
                order += 1
            self.db.commit()
            print("Docs finished uploading")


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

        self.currentParent = None
        self.currentLayer = 0

        self.loadFileList()

    def loadFileList(self, search = None):
        res = None
        if search == None or len(str(search)) <= 0:
            res = ExplorerWidget.db.runQuery(
                """
                SELECT a.created_at, a.name as name, b.name as parent, a.layer, a.parent_id, a.is_directory, a.rowid 
                FROM files a LEFT OUTER JOIN files b ON a.parent_id = b.rowid
                WHERE a.layer = ? AND coalesce(a.parent_id,-1) = ?
                """,
                [self.currentLayer, self.currentParent if self.currentParent != None else -1]
            )
        else:
            res = ExplorerWidget.db.runQuery(
                """
                SELECT a.created_at, a.name as name, b.name as parent, a.layer, a.parent_id, a.is_directory, a.rowid 
                FROM files a LEFT OUTER JOIN files b ON a.parent_id = b.rowid
                WHERE a.file_name REGEXP ?
                """,
                [search]
            )

        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setRowCount(len(res))
        print(res)
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(["File Name", "Add Date", "Directory"])
        self.table.verticalHeader().setVisible(False)
        self.table.resizeColumnsToContents()
        self.table.resizeRowsToContents()
        self.table.setAlternatingRowColors(True)
        
        # self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for i in range(len(res)):
            self.table.setItem(i, 0, QTableWidgetItem(str(res[i][1])))  #File name
            self.table.setItem(i, 1, QTableWidgetItem(str(res[i][0])))  #Date
            self.table.setItem(i, 2, QTableWidgetItem(str(res[i][2])))  #Parent

            fileId = res[i][3]
            # downloadButton = QPushButton(self.table)
            # downloadButton.setText("Download")
            # downloadButton.clicked.connect(partial(self.handleDownload, fileId))
            # self.table.setCellWidget(i,3,downloadButton)

            # deleteButton = QPushButton(self.table)
            # deleteButton.setText("Delete")
            # deleteButton.clicked.connect(partial(self.handleDelete, fileId))
            # self.table.setCellWidget(i,4,deleteButton)
        self.table.resizeColumnsToContents()
        self.table.resizeRowsToContents()
        self.table.setAlternatingRowColors(True)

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
        pass

    @Slot()
    def handlePlus(self):

        #Start file dialog
        dialog = QFileDialog(self.page)
        dialog.setFileMode(QFileDialog.FileMode.ExistingFiles)
        dialog.setViewMode(QFileDialog.ViewMode.List)
        fileNames: list[str] = None

        if dialog.exec():
            fileNames = dialog.selectedFiles()

        #File read one by one
        if fileNames:
            self.worker = UploadWorker(files=fileNames, parentId = self.currentParent, layer = self.currentLayer)
            self.threadPool.start(self.worker)
            