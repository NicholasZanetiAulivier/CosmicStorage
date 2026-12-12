"""The file dialogs and messages behind the Export and Import buttons (see services/BackupService.py)."""
from datetime import date
from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget

from core.logger import getLogger
from services import BackupService, GoogleDrive, VersionService
from widgets.BusyDialog import runBusy
from widgets.utils import describeError

log = getLogger("ui")


def _documents() -> str:
    return QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)


_COMPARISON = {
    VersionService.SAME: "This backup is the same version as your current file list.",
    VersionService.OLDER: "This backup is OLDER than your current file list (an ancestor of it).",
    VersionService.NEWER: "This backup is NEWER than your current file list (made from it).",
    VersionService.DIVERGED: "This backup and your current file list have DIVERGED: each has changes the other lacks.",
}


def _suggestedName() -> str:
    version = ""
    try:
        history = BackupService.currentVersion()[2]
        if history.head:
            version = f"-v{history.versions[history.head]['seq']}"
    except Exception as e:
        log.warning("Could not determine the version (%s)", type(e).__name__)
    return f"CosmicStorage{version}-{date.today():%Y-%m-%d}{BackupService.EXPORT_SUFFIX}"


def exportDialog(parent: QWidget):
    suggested = str(Path(_documents()) / _suggestedName())
    path, _ = QFileDialog.getSaveFileName(parent, "Export backup", suggested,
                                          f"CosmicStorage backup (*{BackupService.EXPORT_SUFFIX})")
    if not path:
        return
    try:
        runBusy(lambda: BackupService.exportBackup(path), "Exporting the backup...", parent)
    except Exception as e:
        log.error("Export failed (%s)", type(e).__name__)
        QMessageBox.warning(parent, "Export", f"Could not export: {describeError(e)}")
        return
    QMessageBox.information(parent, "Export", f"Backup saved to:\n{path}\n\n"
                            "It contains your encryption key and bot token and is not password protected. "
                            "Anyone who gets it can read your files, so keep it somewhere private.\n\n"
                            "Export again after uploading more files: a backup only lists what existed when it was made.")


def importDialog(parent: QWidget) -> bool:
    """Ask for a backup and import it. True if something was imported."""
    path, _ = QFileDialog.getOpenFileName(parent, "Import backup", _documents(),
                                          f"CosmicStorage backups (*{BackupService.EXPORT_SUFFIX} *.csdb);;All files (*)")
    if not path:
        return False
    comparison = runBusy(lambda: BackupService.compareWithCurrent(path), "Reading the backup...", parent)
    note = _COMPARISON.get(comparison, "")
    if GoogleDrive.isConnected():
        note += "\n\nGoogle Drive is connected: the next sync MERGES the imported list with the Drive copy."
    answer = QMessageBox.question(
        parent, "Import backup",
        f"{note.strip()}\n\n" * bool(note) +
        "Importing REPLACES the current file list with the one in the backup. An exported backup also replaces "
        "your settings and encryption key.\n\nCopies of the current ones are kept. Continue?",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
    if answer != QMessageBox.StandardButton.Yes:
        return False
    try:
        everything = runBusy(lambda: BackupService.importBackup(path), "Importing the backup...", parent)
    except Exception as e:
        log.error("Import failed (%s)", type(e).__name__)
        QMessageBox.warning(parent, "Import", f"Could not import: {describeError(e)}\n\nNothing was changed.")
        return False
    what = "File list, settings and encryption key" if everything else "File list"
    QMessageBox.information(parent, "Import", f"{what} imported. Press Start to continue.")
    return True
