from PySide6.QtWidgets import QWidget, QLineEdit, QPushButton, QLabel, QMessageBox
from PySide6.QtCore import Slot
from core.signals import Signals
from core.config import optionalReadConfig, writeConfig
from core.logger import getLogger

log = getLogger("ui")

class StartUpWidget:
    """Screen 1 (res/ui/startUp.ui): asks for the Telegram bot token and chat id.

    This is a plain Python object that wraps the QWidget loaded from the .ui file (`loginPage`);
    child widgets are looked up by their Designer objectName: botToken, chatId, startButton, title.
    If both values are already saved in config.ini, show() skips straight to the explorer.
    Sends Signals.START_UP_SUCCESS to the Application when the user may proceed.
    """

    def __init__(self, loginPage: QWidget, sendSignal):
        # self.passwordHash = getenv("PASSWORD_HASH")

        # if not self.passwordHash:
        #     raise RuntimeError("PASSWORD_HASH must be set")

        self.sendSignal = sendSignal    #callback: Application.signal

        self.page: QWidget = loginPage
        self.page.setWindowTitle("Start Up")

        self.chatId : QLineEdit = self.page.chatId
        self.botToken : QLineEdit = self.page.botToken

        #Pre-fill the fields with whatever was saved last time
        chatId = optionalReadConfig("TELEGRAM", "CHAT_ID")
        self.chatId.setText( chatId if chatId != None else "")

        botToken = optionalReadConfig("TELEGRAM", "BOT_TOKEN")
        self.botToken.setText( botToken if botToken != None else "")

        #Optional: api_id / api_hash from https://my.telegram.org enable the local Bot API server (2 GB files)
        self.apiId : QLineEdit = self.page.apiId
        self.apiHash : QLineEdit = self.page.apiHash
        self.apiId.setText(optionalReadConfig("TELEGRAM", "API_ID") or "")
        self.apiHash.setText(optionalReadConfig("TELEGRAM", "API_HASH") or "")

        self.startButton : QPushButton = self.page.startButton
        self.startButton.pressed.connect(self.handleStart)

        self.title : QLabel = self.page.title

    def show(self):
        self.page.show()
        #Saved credentials -> skip this screen automatically
        if len(self.chatId.text()) > 0 and len(self.botToken.text()) > 0:
            log.info("Saved Telegram credentials found, skipping the start-up screen")
            self.sendSignal(Signals.START_UP_SUCCESS)

    def close(self):
        self.page.setVisible(False)
    
    @Slot()
    def handleStart(self):
        """Start button: validate that both fields are filled, save them, continue."""
        if len(self.chatId.text()) > 0 and len(self.botToken.text()) > 0:
            writeConfig("TELEGRAM", "CHAT_ID", self.chatId.text())
            writeConfig("TELEGRAM", "BOT_TOKEN", self.botToken.text())
            apiId, apiHash = self.apiId.text().strip(), self.apiHash.text().strip()
            if bool(apiId) != bool(apiHash) or (apiId and not apiId.isdigit()):
                QMessageBox.critical(self.page, "Invalid API credentials", "Fill both API ID (a number) and API Hash, or leave both empty to use the 50 MB cloud mode.")
                return
            writeConfig("TELEGRAM", "API_ID", apiId)
            writeConfig("TELEGRAM", "API_HASH", apiHash)
            self.sendSignal(Signals.START_UP_SUCCESS)
        else:
            log.warning("Start-up rejected: bot token and chat id must both be filled")
            QMessageBox.critical(self.page, "Login Failed", "All fields must be filled before logging in!")
            self.title.setText("LOGIN FAILED!")
