"""Where things live, before and after PyInstaller.

* bundleDir(): read-only assets shipped with the app (res/). Frozen builds unpack them
  into sys._MEIPASS; during development they sit in the working directory.
* dataDir(): files the app writes and must keep between runs (the database).
  sys._MEIPASS can be a temporary folder that is deleted on exit (one-file builds),
  so frozen builds use the folder containing the executable instead.

Rules for future code:
  * Reference anything under res/ ONLY through resPath() (or widgets.utils.toResPath, which
    wraps it). Never hard-code "res/..." or use __file__-relative paths.
  * Files the app creates/updates at runtime belong in dataDir(), never in bundleDir().
  * In development the working directory must be the project root (the folder containing
    src/ and res/), because the dev paths are based on os.curdir.
  * Frozen builds must bundle the folder: pyinstaller ... --add-data "res;res"

This module deliberately has no Qt imports so the database layer can use it.
"""
import os
import sys
from pathlib import Path


def isFrozen() -> bool:
    """True when running from a PyInstaller build."""
    return getattr(sys, "frozen", False)


def bundleDir() -> Path:
    """Folder that contains the read-only res/ directory."""
    return Path(sys._MEIPASS) if isFrozen() else Path(os.path.abspath(os.curdir))


def dataDir() -> Path:
    """Folder for persistent, writable files (db.sqlite3)."""
    return Path(sys.executable).resolve().parent if isFrozen() else Path(os.path.abspath(os.curdir))


def resPath(path: str) -> str:
    """resPath('ui/explorer.ui') -> '<bundleDir>/res/ui/explorer.ui' (as a string, ready for Qt)."""
    return f"{bundleDir()}/res/{path}"
