from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QFile, QIODevice
import sys, os

loader:QUiLoader = QUiLoader()

def loadUiFile(source: str, width: int = 800, height: int = 600):
    file = QFile(source)
    if not file.open(QIODevice.ReadOnly):
        raise RuntimeError(f"Cannot open {source}: {file.errorString()}")
    data = loader.load(file)
    data.setFixedSize(width,height)
    file.close()
    if not data:
        raise RuntimeError(loader.errorString())
    return data


def toResPath(path: str):
    application_path = None
    if getattr(sys, 'frozen', False):
        application_path = sys._MEIPASS
    else:
        application_path = os.path.abspath(os.curdir)
    return f"{application_path}/res/{path}"