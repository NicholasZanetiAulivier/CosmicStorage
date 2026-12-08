from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QIcon
from widgets.StartUpWidget import StartUpWidget
from widgets.ExplorerWidget import ExplorerWidget
from core.signals import Signals
from widgets.utils import loadUiFile, toResPath

class Application(QApplication):

    #Constants
    START_SRC: str = "ui/startUp.ui"
    EXPLORER_SRC: str = "ui/explorer.ui"

    loader:QUiLoader = QUiLoader()

    #Managers
    startUpWidget: StartUpWidget = None
    explorerWidget : ExplorerWidget = None

    def __init__(self, /, *, cursorFlashTime = ..., doubleClickInterval = ..., keyboardInputInterval = ..., wheelScrollLines = ..., startDragTime = ..., startDragDistance = ..., styleSheet = ..., autoSipEnabled = ...):
        super().__init__(cursorFlashTime=cursorFlashTime, doubleClickInterval=doubleClickInterval, keyboardInputInterval=keyboardInputInterval, wheelScrollLines=wheelScrollLines, startDragTime=startDragTime, startDragDistance=startDragDistance, styleSheet=styleSheet, autoSipEnabled=autoSipEnabled)
        #Load screens
        startUp = loadUiFile(toResPath(Application.START_SRC), 400, 300)
        self.startUpWidget = StartUpWidget(startUp, self.signal)
        
        explorer = loadUiFile(toResPath(Application.EXPLORER_SRC))
        self.explorerWidget = ExplorerWidget(explorer, self.signal)

        self.setWindowIcon(QIcon(toResPath("icon.png")))

    def __del__(self):
        del Application.startUpWidget;
        del Application.explorerWidget

    def signal(self, sig: int):
        match sig:
            case Signals.START_UP_SUCCESS:
                self.explorerWidget.show()
                self.startUpWidget.close()

    def runApp(self):
        self.startUpWidget.show()
        return self.exec()