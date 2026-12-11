"""The "Google Drive" window: enter the OAuth client, connect / disconnect, sync now."""
import webbrowser

from PySide6.QtCore import Qt, QUrl, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
                               QWidget)

from core.logger import getLogger
from services import GoogleDrive
from widgets.DriveController import DriveController
from widgets.utils import describeError

log = getLogger("ui")

GUIDE_HTML = """
<p><b>Optional.</b> Keeps a backup of your file list on Google Drive and syncs it between computers.</p>
<ol>
<li>At <a href="https://console.cloud.google.com/">console.cloud.google.com</a> create a project and enable the
<b>Google Drive API</b>.</li>
<li>Set up the consent screen (<i>Google Auth Platform</i>), then set its publishing status to
<b>In production</b>. In <i>Testing</i> the sign-in stops working after 7 days.</li>
<li>Under <i>Clients</i> create a client of type <b>Desktop app</b> and copy its ID and secret here.
Use the same ones on every computer.</li>
</ol>
<p><b>The backups are not encrypted.</b> They contain your bot token and encryption key: anyone who can open
them can read your files. Never share the CosmicStorage folder.</p>
"""


class DriveDialog(QDialog):
    def __init__(self, controller: DriveController, parent: QWidget):
        super().__init__(parent)
        self.controller = controller
        self.setWindowTitle("Google Drive backup")
        self.setMinimumWidth(460)

        guide = QLabel(GUIDE_HTML)
        guide.setWordWrap(True)
        guide.setOpenExternalLinks(True)
        saved = GoogleDrive.settings()
        self.clientId = QLineEdit(saved.get("client_id", ""))
        self.clientSecret = QLineEdit(saved.get("client_secret", ""))
        self.clientSecret.setEchoMode(QLineEdit.EchoMode.Password)
        form = QFormLayout()
        form.addRow("Client ID", self.clientId)
        form.addRow("Client secret", self.clientSecret)

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.connectButton = QPushButton("Connect")
        self.connectButton.clicked.connect(self.handleConnect)
        self.disconnectButton = QPushButton("Disconnect")
        self.disconnectButton.clicked.connect(self.handleDisconnect)
        self.syncButton = QPushButton("Sync now")
        self.syncButton.clicked.connect(controller.sync)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        for button in (self.connectButton, self.disconnectButton, self.syncButton):
            button.setAutoDefault(False)
            buttons.addWidget(button)
        buttons.addStretch()
        close.setAutoDefault(False)
        buttons.addWidget(close)

        layout = QVBoxLayout(self)
        layout.addWidget(guide)
        layout.addLayout(form)
        layout.addWidget(self.status)
        layout.addLayout(buttons)
        controller.openUrl.connect(self.showPage, Qt.ConnectionType.QueuedConnection)
        controller.signInFinished.connect(self.signInFinished)
        controller.statusChanged.connect(self.refresh)
        self.refresh()

    @Slot()
    def refresh(self, *_):
        connected = GoogleDrive.isConnected()
        signingIn = self.controller.signingIn
        self.connectButton.setEnabled(not signingIn)
        self.disconnectButton.setEnabled(connected and not signingIn)
        self.syncButton.setEnabled(connected and not signingIn and not self.controller.running)
        if signingIn:
            self.status.setText("Finish signing in in your browser... (Close cancels)")
        elif connected:
            self.status.setText(f"Connected. {self.controller.status}")
        else:
            self.status.setText("Not connected.")

    @Slot(str)
    def showPage(self, url: str):
        if not QDesktopServices.openUrl(QUrl(url)):
            webbrowser.open(url)

    @Slot()
    def handleConnect(self):
        clientId, secret = self.clientId.text().strip(), self.clientSecret.text().strip()
        if not clientId or not secret:
            self.status.setText("Enter the client ID and the client secret first.")
            return
        self.controller.signIn(clientId, secret)
        self.refresh()

    @Slot(object)
    def signInFinished(self, error):
        self.refresh()
        if error is not None:
            self.status.setText(describeError(error, 300))

    @Slot()
    def handleDisconnect(self):
        GoogleDrive.disconnect()
        log.info("Disconnected from Google Drive")
        self.refresh()

    def done(self, result: int):
        self.controller.cancelSignIn()
        self.controller.openUrl.disconnect(self.showPage)
        self.controller.signInFinished.disconnect(self.signInFinished)
        self.controller.statusChanged.disconnect(self.refresh)
        super().done(result)


def driveDialog(controller: DriveController, parent: QWidget):
    dialog = DriveDialog(controller, parent)
    controller.dialog = dialog
    try:
        dialog.exec()
    finally:
        controller.dialog = None
        dialog.deleteLater()
