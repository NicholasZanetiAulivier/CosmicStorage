from PySide6.QtWidgets import QWidget, QLineEdit, QPushButton, QLabel
from PySide6.QtCore import Slot
from os import getenv
from bcrypt import checkpw
from core.signals import Signals

class ExplorerWidget:

    def __init__(self, explorerPage: QWidget, sendSignal):
        # self.passwordHash = getenv("PASSWORD_HASH")

        # if not self.passwordHash:
        #     raise RuntimeError("PASSWORD_HASH must be set")

        # self.sendSignal = sendSignal

        # self.page: QWidget = explorerPage
        self.page: QWidget = explorerPage

        self.page.setWindowTitle("Files Explorer")
        # self.title: QLabel = self.page.title
        # self.loginButton: QPushButton = self.page.loginButton
        # self.password: QLineEdit = self.page.password

        # self.loginButton.clicked.connect(self.login)
        # self.password.returnPressed.connect(self.login)
        pass

    def show(self):
        self.page.show()

    def close(self):
        self.page.setVisible(False)
    
    # @Slot()
    # def login(self):
    #     if checkpw(self.password.text().encode('utf-8'), self.passwordHash.encode('utf-8')):
    #         self.sendSignal(Signals.START_UP_SUCCESS)
    #     else:
    #         self.title.setText("LOGIN FAILED!")
    #         self.password.setText("")