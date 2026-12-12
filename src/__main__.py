"""CosmicStorage: stores files on Telegram (via the Bot API) with a local SQLite index.

HOW IT WORKS
  Upload:   a file is read in parts (up to ~200 MB with the local Bot API server, 20 MB with the hosted API); each part is sent to a Telegram
            chat with sendDocument, encrypted on this computer first. Telegram returns file ids, which are saved in the local database.
            Nothing but those ids/metadata is kept locally, so db.sqlite3 IS the index of all files.
            On quit, an encrypted copy of db.sqlite3 is also uploaded to the chat (ExplorerWidget.backupDatabase).
            Export / Import saves and restores the database, config.ini and the encryption key.
  Explorer: files and folders form a tree (like Windows Explorer) stored in SQLite.
            Implemented: folder/file icons, opening folders (double-click / Enter), up button (blocked at the root),
            path box (editable), new folder (button, Ctrl+Shift+N, right-click), rename (F2 / right-click), move by drag & drop onto a folder row, cut/copy/paste, delete with confirmation (Del / right-click),
            download (double-click a file, right-click, toolbar button), regex search, upload into the folder being viewed
            ("+" button / drag & drop) with a progress dialog that names the destination folder.

RUN:  from the project root (the folder containing src/ and res/):   python src
      (the working directory must be the project root, see core/paths.py; needs Python 3.10+)
      More terminal output: set environment variable COSMICSTORAGE_LOG_LEVEL=DEBUG

PROJECT MAP  (src/ is the import root, so modules import as `core.x`, `widgets.x`, `services.x`)
  __main__.py                  entry point (this file)
  core/logger.py               getLogger(topic): terminal logging, masks bot tokens
  core/config.py               config.ini reader/writer (bot token + chat id)
  core/paths.py                dev vs PyInstaller locations: resPath() for res/, dataDir() for the DB
  core/signals.py              Signals enum: events widgets send to the Application
  services/DatabaseService.py  ALL SQL: DatabaseManager (schema, migration, tree queries, addFile/addFiles)
  services/CryptoService.py    the encryption key and the encrypted format
  services/BackupService.py    export / import, the encrypted database backup
  services/VersionService.py   version history of the file list: which copy is upstream of which
  services/MergeService.py     three-way merge of two diverged file lists
  services/GoogleDrive.py      Google sign-in and Drive API (optional, docs/GOOGLE_DRIVE.md)
  services/DriveSync.py        pull / merge / push of backups on Google Drive
  widgets/DriveController.py   runs the sync at start-up, periodically and on quit
  widgets/DriveDialog.py       the "Google Drive" window (connect, sync now)
  services/BotApiServer.py     starts and stops the local telegram-bot-api server (docs/LOCAL_BOT_API.md)
  services/TelegramManager.py  thin Telegram Bot API client (sendDocument, getFile, ...)
  widgets/GuiApplication.py    Application(QApplication): loads the two screens and switches between them
  widgets/StartUpWidget.py     screen 1: asks for bot token + chat id (res/ui/startUp.ui)
  widgets/ExplorerWidget.py    screen 2: file table, drag & drop / "+" upload, UploadWorker thread
  widgets/UploadProgressDialog.py  modal progress dialog for uploads (res/ui/uploadProgress.ui): 2 bars, counts, Cancel
  widgets/DownloadWorker.py    DownloadWorker thread: joins file parts into local files
  widgets/DownloadProgressDialog.py  progress dialog for downloads (res/ui/downloadProgress.ui)
  widgets/BusyDialog.py        runBusy(): runs a slow call on a pool thread behind a "please wait" dialog (optional Cancel)
  widgets/utils.py             .ui loading, res paths, size/date formatting
  res/ui/*.ui                  screens designed in pyside6-designer; widgets are looked up BY objectName
                               (e.g. self.page.upButton), so keep those names when editing in Designer
  res/sql/schema.sql           database schema (see the comments inside it)

CONVENTIONS
  * Keep the .ui files editable in Designer: build layout there, wire behaviour in Python.
  * UI code never writes SQL; add a method to DatabaseManager instead.
  * sqlite3 connections must not be shared between threads: each thread creates its own DatabaseManager().
  * Long work (uploads) runs in a QRunnable on a QThreadPool; it reports back through Qt signals.
  * Anything else that can take more than a moment (network, process start/stop, big database or file work) must not run
    on the GUI thread bare: wrap it in widgets.BusyDialog.runBusy(). The function runs on another thread, so it creates
    its own DatabaseManager (ExplorerWidget._inWorker) and touches no widgets.
  * Log important actions with core.logger.getLogger(); never log the bot token or Bot API URLs.
"""
from core.config import readOrCreateConfigFile
from core.logger import getLogger
from core.paths import dataDir, isFrozen
import sys

log = getLogger("app")

def appInit():
    readOrCreateConfigFile()

def main():
    appInit()
    log.info("CosmicStorage starting (%s build, data folder: %s)", "frozen" if isFrozen() else "development", dataDir())
    #Imported here, not at the top: importing the GUI modules opens the database (ExplorerWidget has
    #class-level DatabaseManager()/TelegramManager() objects), and the "starting" line above should be
    #printed before that.
    from widgets.GuiApplication import Application
    from services.CryptoService import loadOrCreateKey, CryptoError
    #Start App
    app = Application()
    try:
        loadOrCreateKey()           #generates the key on the very first start
    except (CryptoError, OSError) as e:
        from PySide6.QtWidgets import QMessageBox
        log.error("Encryption key unavailable: %s", e)
        QMessageBox.critical(None, "CosmicStorage", f"The encryption key could not be loaded.\n\n{e}")
        sys.exit(1)
    returnCode = app.runApp()
    log.info("CosmicStorage exited with code %s", returnCode)
    sys.exit(returnCode)


if __name__ == "__main__":
    main()
