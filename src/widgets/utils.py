from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QFile, QIODevice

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
    return f"res/{path}"