r"""Where things live, before and after PyInstaller.

* bundleDir(): read-only assets shipped with the app (res/). Frozen builds unpack them
  into sys._MEIPASS; during development they sit in the working directory.
* keyDir(): the encryption key only. Deliberately apart from the two below, so no update or uninstall touches it.
* dataDir(): files the app writes and must keep between runs (config.ini, the database, bin/, botapi/).
  Frozen builds use %LocalAppData%\\CosmicStorage, because the app is installed under C:\\Program Files, which
  a normal user cannot write to. Data that an older build left next to the exe is moved there once.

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
import shutil
import sys
from pathlib import Path

_LEGACY_ITEMS = ("config.ini", "db.sqlite3", "db.sqlite3.v1.bak", "botapi", "bin")


def isFrozen() -> bool:
    """True when running from a PyInstaller build."""
    return getattr(sys, "frozen", False)


def bundleDir() -> Path:
    """Folder that contains the read-only res/ directory."""
    return Path(sys._MEIPASS) if isFrozen() else Path(os.path.abspath(os.curdir))


def _migrateLegacyData(target: Path) -> None:
    """Move data that older builds kept next to the exe into `target` (only what is not already there)."""
    legacy = Path(sys.executable).resolve().parent
    if legacy == target:
        return
    for name in _LEGACY_ITEMS:
        src, dst = legacy / name, target / name
        if src.exists() and not dst.exists():
            try:
                shutil.move(str(src), str(dst))
            except OSError:
                pass  # e.g. not allowed to remove it from Program Files: the app just starts fresh


def dataDir() -> Path:
    """Folder for persistent, writable files (config.ini, db.sqlite3, bin/, botapi/)."""
    if not isFrozen():
        return Path(os.path.abspath(os.curdir))
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    target = Path(base) / "CosmicStorage"
    first_use = not target.exists()
    if first_use:
        previous = Path(base) / "PyStore"     #folder used before the project was named CosmicStorage
        if previous.is_dir():
            try:
                previous.rename(target)
            except OSError:
                pass
    target.mkdir(parents=True, exist_ok=True)
    if first_use:
        _migrateLegacyData(target)
    return target


def keyDir() -> Path:
    """Per-user folder of the encryption key, the same for development and installed builds:
    %AppData%\\CosmicStorageKeys on Windows, ~/.config/CosmicStorageKeys elsewhere.
    Neither the installer nor the uninstaller knows about it."""
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "CosmicStorageKeys"


def resPath(path: str) -> str:
    """resPath('ui/explorer.ui') -> '<bundleDir>/res/ui/explorer.ui' (as a string, ready for Qt)."""
    return f"{bundleDir()}/res/{path}"
