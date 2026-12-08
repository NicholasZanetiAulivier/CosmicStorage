from PySide6.QtWidgets import QWidget, QLineEdit, QPushButton, QLabel
from PySide6.QtCore import Slot
from PySide6.QtGui import QIcon
from core.signals import Signals
from widgets.utils import toResPath

class ExplorerWidget:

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

        self.pathEdit: QLineEdit = self.page.pathEdit
        self.searchEdit: QLineEdit = self.page.searchEdit

    def show(self):
        self.page.show()

    def close(self):
        self.page.setVisible(False)

    @Slot()
    def handleGoUp(self):
        pass

    @Slot()
    def handleRefresh(self):
        pass