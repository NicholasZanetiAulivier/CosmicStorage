from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QFile, QIODevice
from datetime import datetime
from core.paths import resPath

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
    return resPath(path)


def formatSize(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024:
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def formatTimestamp(value: str) -> str:
    """Database timestamps are UTC ISO 8601; show them in the local time zone."""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(value)
