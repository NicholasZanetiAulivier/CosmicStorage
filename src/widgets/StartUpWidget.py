from PySide6.QtWidgets import QWidget, QLineEdit, QPushButton, QLabel, QMessageBox
from PySide6.QtCore import Slot
from core.signals import Signals
from core.config import optionalReadConfig, writeConfig

class StartUpWidget:

    def __init__(self, loginPage: QWidget, sendSignal):
        # self.passwordHash = getenv("PASSWORD_HASH")

        # if not self.passwordHash:
        #     raise RuntimeError("PASSWORD_HASH must be set")

        self.sendSignal = sendSignal

        self.page: QWidget = loginPage
        self.page.setWindowTitle("Start Up")

        self.apiId : QLineEdit = self.page.apiId
        self.chatId : QLineEdit = self.page.chatId
        self.botToken : QLineEdit = self.page.botToken

        apiId = optionalReadConfig("TELEGRAM", "API_ID")
        self.apiId.setText( apiId if apiId != None else "")

        chatId = optionalReadConfig("TELEGRAM", "CHAT_ID")
        self.chatId.setText( chatId if chatId != None else "")

        botToken = optionalReadConfig("TELEGRAM", "BOT_TOKEN")
        self.botToken.setText( botToken if botToken != None else "")

        self.startButton : QPushButton = self.page.startButton
        self.startButton.pressed.connect(self.handleStart)

        self.title : QLabel = self.page.title

    def show(self):
        self.page.show()
        if len(self.chatId.text()) > 0 and len(self.apiId.text()) > 0 and len(self.botToken.text()) > 0:
            self.sendSignal(Signals.START_UP_SUCCESS)

    def close(self):
        self.page.setVisible(False)
    
    @Slot()
    def handleStart(self):
        if len(self.chatId.text()) > 0 and len(self.apiId.text()) > 0 and len(self.botToken.text()) > 0:
            writeConfig("TELEGRAM", "API_ID", self.apiId.text())
            writeConfig("TELEGRAM", "CHAT_ID", self.chatId.text())
            writeConfig("TELEGRAM", "BOT_TOKEN", self.botToken.text())
            self.sendSignal(Signals.START_UP_SUCCESS)
        else:
            QMessageBox.critical(self.page, "Login Failed", "All fields must be filled before logging in!")
            self.title.setText("LOGIN FAILED!")