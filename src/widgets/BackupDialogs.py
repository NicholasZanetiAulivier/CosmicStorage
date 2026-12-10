"""The file dialogs and messages behind the Export and Import buttons (see services/BackupService.py)."""
from datetime import date
from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget

from core.logger import getLogger
from services import BackupService
from widgets.utils import describeError

log = getLogger("ui")


def _documents() -> str:
    return QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)


def exportDialog(parent: QWidget):
    suggested = str(Path(_documents()) / f"CosmicStorage-{date.today():%Y-%m-%d}{BackupService.EXPORT_SUFFIX}")
    path, _ = QFileDialog.getSaveFileName(parent, "Export backup", suggested,
                                          f"CosmicStorage backup (*{BackupService.EXPORT_SUFFIX})")
    if not path:
        return
    try:
        BackupService.exportBackup(path)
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
    answer = QMessageBox.question(
        parent, "Import backup",
        "Importing REPLACES the current file list with the one in the backup. An exported backup also replaces "
        "your settings and encryption key.\n\nCopies of the current ones are kept. Continue?",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
    if answer != QMessageBox.StandardButton.Yes:
        return False
    try:
        everything = BackupService.importBackup(path)
    except Exception as e:
        log.error("Import failed (%s)", type(e).__name__)
        QMessageBox.warning(parent, "Import", f"Could not import: {describeError(e)}\n\nNothing was changed.")
        return False
    what = "File list, settings and encryption key" if everything else "File list"
    QMessageBox.information(parent, "Import", f"{what} imported. Press Start to continue.")
    return True
