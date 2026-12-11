import re
from PySide6.QtWidgets import QWidget, QLineEdit, QPushButton, QLabel, QMessageBox, QGroupBox, QToolButton
from PySide6.QtCore import Qt, Slot, QUrl
from PySide6.QtGui import QDesktopServices
from core.signals import Signals
from core.config import optionalReadConfig, writeConfig, readOrCreateConfigFile, localModeEnabled
from core.logger import getLogger
from widgets.BackupDialogs import importDialog

log = getLogger("ui")

TELEGRAM_APPS_URL = "https://my.telegram.org/apps"
WINDOW_WIDTH = 480      # the window height follows the layout (see _fitWindow)

_HASH_RUN = re.compile(r"[0-9a-fA-F]{32}")      # an api_hash is always 32 hex characters
_ID_ONLY = re.compile(r"\D*(\d+)\D*")           # "api_id: 1234567" -> "1234567"

GUIDE_HTML = f"""
<p><b>1.</b> Open <a href="{TELEGRAM_APPS_URL}">my.telegram.org</a> and log in with your phone number
(Telegram sends the login code to your Telegram app, not by SMS).</p>
<p><b>2.</b> Choose <b>API development tools</b>.</p>
<p><b>3.</b> Fill in <i>App title</i> and <i>Short name</i> (anything, e.g. "CosmicStorage") and press
<b>Create application</b>. The other fields can stay empty. If the page only says "ERROR", wait a minute,
turn off any VPN and try again.</p>
<p><b>4.</b> Copy <b>App api_id</b> (a number) and <b>App api_hash</b> (32 characters) into CosmicStorage.
Keep the hash private, like a password.</p>
<p><b>5.</b> One-time step for your bot: log it out of Telegram's hosted API by opening<br>
<code>https://api.telegram.org/bot&lt;YOUR_TOKEN&gt;/logOut</code><br>
in a browser, then wait about 10 minutes before pressing Start.</p>
"""


def cleanApiHash(text: str) -> str:
    """Pasted text -> api_hash. Pulls the 32-hex run out of e.g. 'App api_hash: 0123...' and lowercases it."""
    found = _HASH_RUN.search(text)
    return found.group().lower() if found else text.strip()


def cleanApiId(text: str) -> str:
    """Pasted text -> api_id. A pasted hash is ignored; 'api_id: 1234567' becomes '1234567'."""
    text = _HASH_RUN.sub(" ", text).strip()
    found = _ID_ONLY.fullmatch(text)
    return found.group(1) if found else text


def validateApiCredentials(apiId: str, apiHash: str):
    """Return (state, message). state is 'ok', 'warn' or 'error'; only 'ok' may be saved."""
    if not apiId and not apiHash:
        return "warn", "Local mode needs an API ID and API Hash. Enter them, or untick the box to use cloud mode (20 MB parts)."
    if not apiId:
        return "warn", "API ID is missing."
    if not apiId.isdigit():
        return "error", "The API ID is only digits, e.g. 1234567 (not the API Hash)."
    if not apiHash:
        return "warn", "API Hash is missing."
    if len(apiHash) != 32:
        return "error", f"The API Hash is 32 characters long; you entered {len(apiHash)}."
    if not re.fullmatch(r"[0-9a-f]{32}", apiHash):
        return "error", "The API Hash only contains the characters 0-9 and a-f."
    return "ok", "Local mode: files are stored in 200 MB parts. Your bot must be logged out of the cloud API once (see the guide)."


class StartUpWidget:
    """Screen 1 (res/ui/startUp.ui): asks for the Telegram bot token, chat id and (optionally) API ID / Hash.

    This is a plain Python object that wraps the QWidget loaded from the .ui file (`loginPage`);
    child widgets are looked up by their Designer objectName:
        botToken, chatId, startButton, title                      (required)
        apiGroup (checkable QGroupBox), apiId, apiHash            (optional 200 MB parts mode)
        showHashButton, getApiButton, howToButton, apiStatus      (API helpers)
        importButton                                              (restore an exported backup, e.g. on a new PC)
    If both bot values are already saved in config.ini, show() skips straight to the explorer
    (unless the user came back from the explorer: show(skipIfSaved=False)).
    The "Local Bot API server" checkbox (apiGroup) mirrors config.ini [TELEGRAM] LOCAL_MODE: ticked = local mode
    (API ID/Hash required), unticked = cloud mode (saved credentials are kept). The status line under the form always
    says which mode will be used and why.
    Sends Signals.START_UP_SUCCESS to the Application when the user may proceed.
    """

    def __init__(self, loginPage: QWidget, sendSignal):
        # self.passwordHash = getenv("PASSWORD_HASH")

        # if not self.passwordHash:
        #     raise RuntimeError("PASSWORD_HASH must be set")

        self.sendSignal = sendSignal    #callback: Application.signal

        self.page: QWidget = loginPage
        self.page.setWindowTitle("CosmicStorage - Start Up")

        self.chatId : QLineEdit = self.page.chatId
        self.botToken : QLineEdit = self.page.botToken

        #Pre-fill the fields with whatever was saved last time
        chatId = optionalReadConfig("TELEGRAM", "CHAT_ID")
        self.chatId.setText( chatId if chatId != None else "")

        botToken = optionalReadConfig("TELEGRAM", "BOT_TOKEN")
        self.botToken.setText( botToken if botToken != None else "")

        #Optional: api_id / api_hash from https://my.telegram.org enable the local Bot API server (200 MB parts)
        self.apiGroup : QGroupBox = self.page.apiGroup
        self.apiId : QLineEdit = self.page.apiId
        self.apiHash : QLineEdit = self.page.apiHash
        self.apiStatus : QLabel = self.page.apiStatus
        savedApiId = (optionalReadConfig("TELEGRAM", "API_ID") or "").strip()
        savedApiHash = (optionalReadConfig("TELEGRAM", "API_HASH") or "").strip()
        self.apiId.setText(savedApiId)
        self.apiHash.setText(savedApiHash)
        self.apiGroup.setTitle("Local Bot API server: 200 MB parts")
        self.apiGroup.setChecked(localModeEnabled())     #the box IS the LOCAL_MODE switch (config.ini)

        self.showHashButton : QToolButton = self.page.showHashButton
        self.showHashButton.toggled.connect(self.handleShowHash)
        self.page.getApiButton.clicked.connect(self.openTelegramSite)
        self.page.howToButton.clicked.connect(self.showGuide)

        #Live feedback while typing; pasted text is tidied up when the field loses focus
        self.apiGroup.toggled.connect(self.updateApiStatus)
        self.apiId.textChanged.connect(self.updateApiStatus)
        self.apiHash.textChanged.connect(self.updateApiStatus)
        self.apiId.editingFinished.connect(self.tidyApiFields)
        self.apiHash.editingFinished.connect(self.tidyApiFields)

        self.startButton : QPushButton = self.page.startButton
        self.startButton.clicked.connect(self.handleStart)
        self.page.importButton.clicked.connect(self.handleImport)
        for field in (self.botToken, self.chatId, self.apiId, self.apiHash):
            field.returnPressed.connect(self.handleStart)       #Enter in any field = Start

        self.title : QLabel = self.page.title
        self.titleText = self.title.text()
        for field in (self.botToken, self.chatId):
            field.textChanged.connect(self.clearFailure)

        self.updateApiStatus()
        self._fitWindow()

    def _fitWindow(self):
        """Application loads this form with loadUiFile(..., 400, 360), which locks a size that is too
        small for the layout designed in Designer. Re-lock it to WINDOW_WIDTH x (whatever height the
        layout needs), so editing the .ui in Designer never needs a code change here."""
        layout = self.page.layout()
        self.page.setMinimumSize(0, 0)
        self.page.setMaximumSize(16777215, 16777215)
        layout.activate()
        height = layout.totalHeightForWidth(WINDOW_WIDTH) if layout.hasHeightForWidth() else layout.totalSizeHint().height()
        self.page.setFixedSize(WINDOW_WIDTH, max(height, layout.totalMinimumSize().height()))

    def show(self, skipIfSaved: bool = True):
        """Show the screen. With skipIfSaved (the app start) saved credentials continue straight to the explorer;
        coming back from the explorer passes False and also re-reads config.ini, so a hand edit
        of e.g. LOCAL_MODE is picked up (what is typed in the fields is kept)."""
        if not skipIfSaved:
            readOrCreateConfigFile()
            self.apiGroup.setChecked(localModeEnabled())
            self.updateApiStatus()
        self.page.show()
        self.page.raise_()
        self.page.activateWindow()
        #Saved credentials -> skip this screen automatically, unless that would hide a problem:
        #local mode is wanted but there is no API ID/Hash, so the user has to see the warning.
        if skipIfSaved and len(self.chatId.text()) > 0 and len(self.botToken.text()) > 0:
            if localModeEnabled() and not self.hasSavedApiCredentials():
                log.warning("Local mode is on but no API ID/Hash is saved: staying on the start-up screen")
                return
            log.info("Saved Telegram credentials found, skipping the start-up screen")
            self.sendSignal(Signals.START_UP_SUCCESS)

    def close(self):
        self.page.setVisible(False)

    def loadSettings(self):
        """Refill the fields from config.ini (after an import or a Drive sync changed it)."""
        for field, key in ((self.botToken, "BOT_TOKEN"), (self.chatId, "CHAT_ID"), (self.apiId, "API_ID"), (self.apiHash, "API_HASH")):
            field.setText((optionalReadConfig("TELEGRAM", key) or "").strip())
        self.apiGroup.setChecked(localModeEnabled())

    @Slot()
    def handleImport(self):
        if importDialog(self.page):
            self.sendSignal(Signals.BACKUP_IMPORTED)

    # ---- API ID / API Hash helpers -------------------------------------------------------------

    @staticmethod
    def hasSavedApiCredentials() -> bool:
        return bool((optionalReadConfig("TELEGRAM", "API_ID") or "").strip() and (optionalReadConfig("TELEGRAM", "API_HASH") or "").strip())

    def currentApiValues(self):
        """(api_id, api_hash) from the fields, cleaned of whitespace / pasted labels."""
        rawId, rawHash = self.apiId.text(), self.apiHash.text()
        apiHash = cleanApiHash(rawHash) if rawHash.strip() else ""
        if not apiHash and _HASH_RUN.search(rawId):     #both values pasted into the ID field
            apiHash = cleanApiHash(rawId)
        return cleanApiId(rawId), apiHash

    def setStatus(self, state: str, text: str):
        """Show the mode / problem in the status bar; `state` drives the colour (see the .ui stylesheet)."""
        self.apiStatus.setText(text)
        self.apiStatus.setProperty("state", state)
        style = self.apiStatus.style()
        style.unpolish(self.apiStatus)      #re-apply the stylesheet for the new property value
        style.polish(self.apiStatus)

    @Slot()
    def updateApiStatus(self, *_):
        if not self.apiGroup.isChecked():
            self.setStatus("neutral", "Cloud mode: files are stored in 20 MB parts. Tick the box to use the local server (200 MB parts).")
            return
        apiId, apiHash = self.currentApiValues()
        self.setStatus(*validateApiCredentials(apiId, apiHash))

    @Slot()
    def tidyApiFields(self):
        """After editing: replace pasted junk ('App api_id: 123', trailing spaces, upper-case hash) with the clean value."""
        apiId, apiHash = self.currentApiValues()
        for field, value in ((self.apiId, apiId), (self.apiHash, apiHash)):
            if field.text() != value:
                field.setText(value)

    @Slot(bool)
    def handleShowHash(self, shown: bool):
        self.apiHash.setEchoMode(QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password)
        self.showHashButton.setText("Hide" if shown else "Show")

    @Slot()
    def openTelegramSite(self):
        log.info("Opening %s", TELEGRAM_APPS_URL)
        if not QDesktopServices.openUrl(QUrl(TELEGRAM_APPS_URL)):
            QMessageBox.information(self.page, "Open manually", f"Could not open your browser. Go to:\n{TELEGRAM_APPS_URL}")

    @Slot()
    def showGuide(self):
        box = QMessageBox(self.page)
        box.setWindowTitle("How to get an API ID and API Hash")
        box.setIcon(QMessageBox.Icon.Information)
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText(GUIDE_HTML)
        box.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)    #makes the link clickable
        box.exec()

    @Slot()
    def clearFailure(self):
        if self.title.text() != self.titleText:
            self.title.setText(self.titleText)

    # ---- Start ---------------------------------------------------------------------------------

    @Slot()
    def handleStart(self):
        """Start button: validate everything first, then save and continue."""
        if not (len(self.chatId.text()) > 0 and len(self.botToken.text()) > 0):
            log.warning("Start-up rejected: bot token and chat id must both be filled")
            QMessageBox.critical(self.page, "Login Failed", "Bot token and chat id must be filled before logging in!")
            self.title.setText("LOGIN FAILED!")
            return

        if self.apiGroup.isChecked():
            self.tidyApiFields()
            apiId, apiHash = self.currentApiValues()
            state, message = validateApiCredentials(apiId, apiHash)
            if state != "ok":
                log.warning("Start-up rejected: API ID / API Hash not valid")
                QMessageBox.critical(self.page, "Invalid API credentials", message)
                (self.apiId if not apiId.isdigit() else self.apiHash).setFocus()
                return
            writeConfig("TELEGRAM", "API_ID", apiId)
            writeConfig("TELEGRAM", "API_HASH", apiHash)
        #Box unticked = cloud mode (20 MB parts). Saved API credentials are left alone so ticking the box later is easy.
        writeConfig("TELEGRAM", "LOCAL_MODE", "true" if self.apiGroup.isChecked() else "false")
        writeConfig("TELEGRAM", "CHAT_ID", self.chatId.text())
        writeConfig("TELEGRAM", "BOT_TOKEN", self.botToken.text())
        self.sendSignal(Signals.START_UP_SUCCESS)
