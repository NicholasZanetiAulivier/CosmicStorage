from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QIcon
from widgets.StartUpWidget import StartUpWidget
from widgets.ExplorerWidget import ExplorerWidget
from widgets.DriveController import DriveController
from widgets.DriveDialog import driveDialog
from core.signals import Signals
from core.paths import isFrozen
from services.BotApiServer import BotApiServer
from widgets.BusyDialog import runBusy, setBusyMessage
from core.logger import getLogger
from widgets.utils import loadUiFile, toResPath

log = getLogger("app")

class Application(QApplication):
    """The QApplication. Owns both screens and decides which one is visible.

    Screen flow:  StartUpWidget  --Signals.START_UP_SUCCESS-->  ExplorerWidget
    Screens never reference each other; they call the `sendSignal` callback they are given
    (self.signal below) and this class reacts in signal().
    """

    #Constants: paths relative to res/ (resolved by toResPath, which handles PyInstaller)
    START_SRC: str = "ui/startUp.ui"
    EXPLORER_SRC: str = "ui/explorer.ui"

    loader:QUiLoader = QUiLoader()

    #Managers (class-level defaults; the instances are created in __init__)
    startUpWidget: StartUpWidget = None
    explorerWidget : ExplorerWidget = None

    def __init__(self, /, *, cursorFlashTime = ..., doubleClickInterval = ..., keyboardInputInterval = ..., wheelScrollLines = ..., startDragTime = ..., startDragDistance = ..., styleSheet = ..., autoSipEnabled = ...):
        super().__init__(cursorFlashTime=cursorFlashTime, doubleClickInterval=doubleClickInterval, keyboardInputInterval=keyboardInputInterval, wheelScrollLines=wheelScrollLines, startDragTime=startDragTime, startDragDistance=startDragDistance, styleSheet=styleSheet, autoSipEnabled=autoSipEnabled)
        #Load screens from the Designer files; each widget class wraps one loaded .ui form
        startUp = loadUiFile(toResPath(Application.START_SRC), 400, 360)
        self.startUpWidget = StartUpWidget(startUp, self.signal)
        
        explorer = loadUiFile(toResPath(Application.EXPLORER_SRC))
        self.explorerWidget = ExplorerWidget(explorer, self.signal)

        self.setWindowIcon(QIcon(toResPath("icon.png")))

        #Optional Google Drive sync; does nothing until connected through one of the "Google Drive" buttons
        self.drive = DriveController(self.explorerWidget, self.startUpWidget)
        self.drive.statusChanged.connect(self.explorerWidget.showDriveStatus)
        for page in (startUp, explorer):
            page.driveButton.clicked.connect(lambda _=False, page=page: driveDialog(self.drive, page))

        #One handler for all the slow work on quit (see shutDown), so it runs behind a single busy window
        self.aboutToQuit.connect(self.shutDown)

    def __del__(self):
        del Application.startUpWidget;
        del Application.explorerWidget

    def signal(self, sig: int):
        """Receives Signals.* events from the screens and switches screens."""
        match sig:
            case Signals.START_UP_SUCCESS:
                log.info("Start-up finished, opening the explorer")
                #Connecting is slow: show() covers the start-up screen with a busy window meanwhile. If the user
                #cancels or it fails, the start-up screen stays.
                if self.explorerWidget.show(busyParent=self.startUpWidget.page):
                    self.startUpWidget.close()
            case Signals.GO_TO_START_UP:
                log.info("Going back to the start-up screen")
                self.explorerWidget.close()
                self.startUpWidget.show(skipIfSaved=False)
                self.stopBotApiServer()     #the settings may change; the explorer starts it again (with the new settings) on Start
            case Signals.BACKUP_IMPORTED:
                self.explorerWidget.close()     #also: no database backup on quit until Start was pressed again
                self.explorerWidget.reset()
                self.startUpWidget.loadSettings()
                self.startUpWidget.show(skipIfSaved=False)
                self.stopBotApiServer()

    def stopBotApiServer(self):
        """Stop the local Bot API server (it can take a few seconds) behind a busy window over the start-up screen."""
        if BotApiServer.isRunning():
            runBusy(BotApiServer.stop, "Stopping the local Bot API server...", self.startUpWidget.page)

    def shutDown(self):
        """Application.aboutToQuit: the last Google Drive sync, the database backup to Telegram, stopping the local
        server. The windows are already gone, so a busy window says what the process is still doing.

        Order matters: the Drive sync goes first so that the Telegram backup already has what was merged from the Drive,
        and the database backup needs the local Bot API server, so it runs before the server stops. In a built app the
        server's folder (<app data>/botapi) is deleted last, once the server is no longer using it."""
        self.drive.beginQuit()      #timers belong to this thread
        work = []
        if self.drive.hasQuitWork():
            work.append(("Backing up to Google Drive...", self.drive.syncOnQuit))
        if self.explorerWidget.connected:
            work.append(("Uploading the database backup to Telegram...", self.explorerWidget.backupDatabase))
        if BotApiServer.isRunning():
            work.append(("Stopping the local Bot API server...", BotApiServer.stop))
        if isFrozen() and BotApiServer.workDir().exists():      #built app only: a development checkout keeps its folder
            work.append(("Cleaning up the Bot API server's files...", BotApiServer.removeWorkDir))
        if not work:
            return

        def run():
            for message, step in work:
                setBusyMessage(message)
                try:
                    step()
                except Exception:
                    log.exception("Shutdown step failed: %s", message)

        runBusy(run, work[0][0], None, detail="CosmicStorage closes when this is done.", delay=0.0)

    def runApp(self):
        """Show the first screen and enter the Qt event loop; returns the exit code."""
        self.drive.bootSync()       #before the first screen, which may take its settings from the Drive
        self.startUpWidget.show()
        return self.exec()
