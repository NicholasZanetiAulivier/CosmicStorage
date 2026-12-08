from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QFile, QIODevice
from widgets.StartUpWidget import StartUpWidget
from widgets.ExplorerWidget import ExplorerWidget
from core.signals import Signals

class Application(QApplication):

    #Constants
    START_SRC: str = "src/widgets/startUp.ui"
    EXPLORER_SRC: str = "src/widgets/explorer.ui"

    loader:QUiLoader = QUiLoader()

    #Managers
    startUpWidget: StartUpWidget = None
    explorerWidget : ExplorerWidget = None

    def __init__(self, /, *, cursorFlashTime = ..., doubleClickInterval = ..., keyboardInputInterval = ..., wheelScrollLines = ..., startDragTime = ..., startDragDistance = ..., styleSheet = ..., autoSipEnabled = ...):
        super().__init__(cursorFlashTime=cursorFlashTime, doubleClickInterval=doubleClickInterval, keyboardInputInterval=keyboardInputInterval, wheelScrollLines=wheelScrollLines, startDragTime=startDragTime, startDragDistance=startDragDistance, styleSheet=styleSheet, autoSipEnabled=autoSipEnabled)
        #Load screens
        startUp = Application.loadUiFile(Application.START_SRC, 400, 300)
        self.startUpWidget = StartUpWidget(startUp, self.signal)
        
        explorer = Application.loadUiFile(Application.EXPLORER_SRC)
        self.explorerWidget = ExplorerWidget(explorer, self.signal)

    def __del__(self):
        del Application.startUpWidget;
        del Application.explorerWidget

    def loadUiFile(source: str, width: int = 800, height: int = 600):
        file = QFile(source)
        if not file.open(QIODevice.ReadOnly):
           raise RuntimeError(f"Cannot open {source}: {file.errorString()}")
        data = Application.loader.load(file)
        data.setFixedSize(width,height)
        file.close()
        if not data:
            raise RuntimeError(Application.loader.errorString())
        return data

    def signal(self, sig: int):
        match sig:
            case Signals.START_UP_SUCCESS:
                self.explorerWidget.show()
                self.startUpWidget.close()

    def runApp(self):
        self.startUpWidget.show()
        return self.exec()