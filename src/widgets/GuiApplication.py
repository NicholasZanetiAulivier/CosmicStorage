from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QIcon
from widgets.StartUpWidget import StartUpWidget
from widgets.ExplorerWidget import ExplorerWidget
from core.signals import Signals
from services.BotApiServer import BotApiServer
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

        #Order matters: the database backup needs the local Bot API server, so it runs before the server stops
        self.aboutToQuit.connect(self.explorerWidget.backupDatabase)
        self.aboutToQuit.connect(BotApiServer.stop)

    def __del__(self):
        del Application.startUpWidget;
        del Application.explorerWidget

    def signal(self, sig: int):
        """Receives Signals.* events from the screens and switches screens."""
        match sig:
            case Signals.START_UP_SUCCESS:
                log.info("Start-up finished, opening the explorer")
                self.explorerWidget.show()
                self.startUpWidget.close()
            case Signals.GO_TO_START_UP:
                log.info("Going back to the start-up screen")
                self.explorerWidget.close()
                BotApiServer.stop()     #the settings may change; the explorer starts it again (with the new settings) on Start
                self.startUpWidget.show(skipIfSaved=False)
            case Signals.BACKUP_IMPORTED:
                self.explorerWidget.close()     #also: no database backup on quit until Start was pressed again
                BotApiServer.stop()
                self.explorerWidget.reset()
                self.startUpWidget.loadSettings()
                self.startUpWidget.show(skipIfSaved=False)

    def runApp(self):
        """Show the first screen and enter the Qt event loop; returns the exit code."""
        self.startUpWidget.show()
        return self.exec()
