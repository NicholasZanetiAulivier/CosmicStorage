"""Where things live, before and after PyInstaller.

* bundleDir(): read-only assets shipped with the app (res/). Frozen builds unpack them
  into sys._MEIPASS; during development they sit in the working directory.
* dataDir(): files the app writes and must keep between runs (the database).
  sys._MEIPASS can be a temporary folder that is deleted on exit (one-file builds),
  so frozen builds use the folder containing the executable instead.

This module deliberately has no Qt imports so the database layer can use it.
"""
import os
import sys
from pathlib import Path


def isFrozen() -> bool:
    return getattr(sys, "frozen", False)


def bundleDir() -> Path:
    return Path(sys._MEIPASS) if isFrozen() else Path(os.path.abspath(os.curdir))


def dataDir() -> Path:
    return Path(sys.executable).resolve().parent if isFrozen() else Path(os.path.abspath(os.curdir))


def resPath(path: str) -> str:
    return f"{bundleDir()}/res/{path}"
