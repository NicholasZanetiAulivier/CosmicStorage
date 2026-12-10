"""Export / import of everything needed to use the files stored on Telegram from another computer.

AN EXPORT (*.csbackup) is a zip with
    manifest.json    {"app": "CosmicStorage", "format": 1}
    db.sqlite3       the index of all stored files
    config.ini       the settings (bot token, chat id, API credentials)
    encryption.key   the key the files are encrypted with
It is NOT encrypted: whoever has it can use the bot and read the files.

IMPORT also accepts the database backup the app uploads to the chat on quit (*.csdb: only the database,
encrypted, so it needs the key already on this computer; settings and key stay as they are).

Everything is checked before anything is replaced. A database with another schema is refused (not erased).
What an import replaces is kept: db.sqlite3.before-import, config.ini.before-import and the old key file.
"""
import configparser
import io
import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from core.config import CONFIG_FILE, readOrCreateConfigFile
from core.logger import getLogger
from services import CryptoService
from services.DatabaseService import DatabaseManager

log = getLogger("backup")

EXPORT_SUFFIX = ".csbackup"
CHAT_BACKUP_NAME = "cosmicstorage-database.csdb"
_FORMAT = 1
_DB, _CONFIG, _KEY, _MANIFEST = "db.sqlite3", "config.ini", CryptoService.KEY_FILE, "manifest.json"


class BackupError(RuntimeError):
    """str(e) can be shown to the user."""


def _copyDatabase(source: Path, destination: Path):
    """Consistent copy of an SQLite database, also while other connections use either file."""
    src, dst = sqlite3.connect(source), None
    try:
        dst = sqlite3.connect(destination)
        src.backup(dst)
    finally:
        src.close()
        if dst is not None:
            dst.close()


def _databaseSnapshot() -> bytes:
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / _DB
        _copyDatabase(DatabaseManager.dbPath(), copy)
        return copy.read_bytes()


def encryptedDatabaseBackup() -> io.BytesIO:
    """The database, encrypted, ready for TelegramManager.sendDocument."""
    data = io.BytesIO(CryptoService.encryptBytes(_databaseSnapshot(), CryptoService.loadOrCreateKey()))
    data.name = CHAT_BACKUP_NAME        #the file name Telegram shows
    return data


def exportBackup(destination: str | Path):
    destination = Path(destination)
    key = CryptoService.loadOrCreateKey()
    readOrCreateConfigFile()                        #makes sure config.ini exists
    temp = destination.with_name(destination.name + ".tmp")
    try:
        temp.unlink(missing_ok=True)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as raw, zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(_MANIFEST, json.dumps({"app": "CosmicStorage", "format": _FORMAT}))
            z.writestr(_DB, _databaseSnapshot())
            z.writestr(_CONFIG, Path(CONFIG_FILE).read_bytes())
            z.writestr(_KEY, key.hex() + "\n")
        os.replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)
    log.info("Exported a backup to %s", destination)


def _checkDatabase(path: Path):
    """Raise BackupError unless `path` is an intact database of this version of the app."""
    try:
        if not DatabaseManager.isCurrent(path):
            raise BackupError("The backup's database was made by a different version of CosmicStorage.")
    except sqlite3.Error as e:
        raise BackupError("The backup's database is damaged.") from e


def _readExport(source: Path) -> tuple[bytes, bytes, bytes]:
    """(database, config.ini, key) of an export, each checked."""
    try:
        with zipfile.ZipFile(source) as z:
            manifest = json.loads(z.read(_MANIFEST))
            if manifest != {"app": "CosmicStorage", "format": _FORMAT}:
                raise BackupError("This backup format is not supported.")
            database, config, keyText = z.read(_DB), z.read(_CONFIG), z.read(_KEY)
        configparser.ConfigParser().read_string(config.decode("utf-8", "strict"))
        key = CryptoService.parseKey(keyText.decode("ascii", "replace"))
    except (zipfile.BadZipFile, KeyError, ValueError, configparser.Error) as e:
        #the message is not shown or logged: it can quote lines of config.ini, which are secrets
        raise BackupError("This is not a complete CosmicStorage backup, or it is damaged.") from e
    return database, config, key


def importBackup(source: str | Path) -> bool:
    """Replace the database (and, for an export, settings and key) with the ones in `source`.
    Returns True if settings and key were imported too. Raises BackupError / CryptoError; nothing is changed then."""
    source = Path(source)
    with open(source, "rb") as f:
        fromChat = f.read(len(CryptoService.MAGIC)) == CryptoService.MAGIC
    config = key = None
    if fromChat:
        database = CryptoService.decryptBytes(source.read_bytes(), CryptoService.loadOrCreateKey())
    else:
        database, config, key = _readExport(source)

    current = DatabaseManager.dbPath()
    configPath = Path(CONFIG_FILE)
    with tempfile.TemporaryDirectory() as folder:
        incoming = Path(folder) / _DB
        incoming.write_bytes(database)
        _checkDatabase(incoming)

        #Keep what is about to be replaced
        previousDb = current.with_name(current.name + ".before-import")
        previousDb.unlink(missing_ok=True)
        _copyDatabase(current, previousDb)
        previousKey = CryptoService.loadOrCreateKey() if CryptoService.keyPath().exists() else None
        if config is not None and configPath.exists():
            shutil.copy2(configPath, configPath.with_name(configPath.name + ".before-import"))
        previousConfig = configPath.read_bytes() if configPath.exists() else None
        try:
            if key is not None:
                CryptoService.installKey(key)
            #Copied INTO the live file (not renamed over it), which works while it is open, also on Windows
            _copyDatabase(incoming, current)
            if config is not None:
                configPath.write_bytes(config)
        except BaseException:
            log.error("Import failed, putting the previous files back")
            if previousKey is not None:
                CryptoService.installKey(previousKey)
            _copyDatabase(previousDb, current)
            if previousConfig is not None:
                configPath.write_bytes(previousConfig)
            raise
    readOrCreateConfigFile()
    log.info("Imported a backup from %s (%s)", source, "database only" if fromChat else "database, settings and key")
    return not fromChat
