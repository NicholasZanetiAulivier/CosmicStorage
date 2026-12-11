"""Export / import of everything needed to use the files stored on Telegram from another computer.

AN EXPORT (*.csbackup) is a zip with
    manifest.json    {"app": "CosmicStorage", "format": 1}
    db.sqlite3       the index of all stored files
    config.ini       the settings (bot token, chat id, API credentials)
    encryption.key   the key the files are encrypted with
    history.json     which version this is and what it was made from (services/VersionService.py)
    keys/<id>.key    further keys some of the files may be encrypted with (only if there are any)
It is NOT encrypted: whoever has it can use the bot and read the files.
Google Drive sync (services/DriveSync.py) uploads this same format.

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
from dataclasses import dataclass
from pathlib import Path

from core.config import CONFIG_FILE, readOrCreateConfigFile
from core.logger import getLogger
from services import CryptoService, VersionService
from services.DatabaseService import DatabaseManager

log = getLogger("backup")

EXPORT_SUFFIX = ".csbackup"
CHAT_BACKUP_NAME = "cosmicstorage-database.csdb"
_FORMAT = 1
_DB, _CONFIG, _KEY, _MANIFEST = "db.sqlite3", "config.ini", CryptoService.KEY_FILE, "manifest.json"
_HISTORY, _KEYS = "history.json", "keys/"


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


def writeBackup(target, database: bytes, stamp: dict | None):
    """Write the export format into `target` (a binary file object). `stamp` is History.stamp() of `database`."""
    key = CryptoService.loadOrCreateKey()
    readOrCreateConfigFile()                        #makes sure config.ini exists
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(_MANIFEST, json.dumps({"app": "CosmicStorage", "format": _FORMAT}))
        z.writestr(_DB, database)
        z.writestr(_CONFIG, Path(CONFIG_FILE).read_bytes())
        z.writestr(_KEY, key.hex() + "\n")
        if stamp is not None:
            z.writestr(_HISTORY, json.dumps(stamp))
        for other in CryptoService.otherKeys():
            z.writestr(f"{_KEYS}{CryptoService.keyId(other).hex()}.key", other.hex() + "\n")


def currentVersion() -> tuple[bytes, dict, "VersionService.History"]:
    """(database bytes, its tree, history) of this moment, with local changes recorded as a version."""
    with VersionService.lock, tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / _DB
        _copyDatabase(DatabaseManager.dbPath(), copy)
        tree, tag = DatabaseManager.readTree(copy)
        if not tag:                 #a database sync has not seen yet (see VersionService)
            DatabaseManager().setApplicationId(VersionService.newTag())
            _copyDatabase(DatabaseManager.dbPath(), copy)
            tree, tag = DatabaseManager.readTree(copy)
        history = VersionService.History()
        history.commit(tree, tag)
        return copy.read_bytes(), tree, history


def keepCopy(suffix: str):
    """Save the live database as db.sqlite3<suffix> before it gets replaced."""
    current = DatabaseManager.dbPath()
    previous = current.with_name(current.name + suffix)
    previous.unlink(missing_ok=True)
    _copyDatabase(current, previous)


def exportBackup(destination: str | Path):
    destination = Path(destination)
    database, _, history = currentVersion()
    temp = destination.with_name(destination.name + ".tmp")
    try:
        temp.unlink(missing_ok=True)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as raw:
            writeBackup(raw, database, history.stamp())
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


@dataclass
class Export:
    """The checked contents of an export."""
    database: bytes
    config: bytes
    key: bytes
    otherKeys: list[bytes]
    stamp: dict | None          #None for backups made before versions existed


def readExport(source) -> Export:
    """Read an export (a path or a binary file object). The database itself is checked by readTree/importBackup."""
    try:
        with zipfile.ZipFile(source) as z:
            manifest = json.loads(z.read(_MANIFEST))
            if manifest != {"app": "CosmicStorage", "format": _FORMAT}:
                raise BackupError("This backup format is not supported.")
            database, config, keyText = z.read(_DB), z.read(_CONFIG), z.read(_KEY)
            stamp = json.loads(z.read(_HISTORY)) if _HISTORY in z.namelist() else None
            others = [CryptoService.parseKey(z.read(n).decode("ascii", "replace"))
                      for n in z.namelist() if n.startswith(_KEYS)]
        configparser.ConfigParser().read_string(config.decode("utf-8", "strict"))
        key = CryptoService.parseKey(keyText.decode("ascii", "replace"))
        if stamp is not None and stamp["head"] not in stamp["versions"]:
            raise ValueError("bad history")
    except (zipfile.BadZipFile, KeyError, ValueError, TypeError, configparser.Error) as e:
        #the message is not shown or logged: it can quote lines of config.ini, which are secrets
        raise BackupError("This is not a complete CosmicStorage backup, or it is damaged.") from e
    return Export(database, config, key, others, stamp)


def readTree(database: bytes) -> dict:
    """The file tree inside a backup's database, after checking the database."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / _DB
        path.write_bytes(database)
        _checkDatabase(path)
        return DatabaseManager.readTree(path)[0]


def compareWithCurrent(source: str | Path) -> str | None:
    """VersionService.SAME / OLDER / NEWER / DIVERGED: what the export at `source` is compared to the current
    file list. None if that cannot be told (a chat backup, an export without history, or nothing here yet)."""
    try:
        stamp = readExport(source).stamp
        history = currentVersion()[2]
        if stamp is None or history.head is None:
            return None
        return VersionService.relation({**stamp["versions"], **history.versions}, stamp["head"], history.head)
    except (BackupError, CryptoService.CryptoError, OSError, sqlite3.Error):
        return None                 #the import itself reports what is wrong


def importBackup(source: str | Path) -> bool:
    """Replace the database (and, for an export, settings and key) with the ones in `source`.
    Returns True if settings and key were imported too. Raises BackupError / CryptoError; nothing is changed then."""
    source = Path(source)
    with open(source, "rb") as f:
        fromChat = f.read(len(CryptoService.MAGIC)) == CryptoService.MAGIC
    config = key = None
    otherKeys = []
    if fromChat:
        database = CryptoService.decryptBytes(source.read_bytes(), CryptoService.loadOrCreateKey())
    else:
        export = readExport(source)
        database, config, key, otherKeys = export.database, export.config, export.key, export.otherKeys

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
    for other in otherKeys:
        CryptoService.addKey(other)
    #The user chose to replace the list, so it is not "an older version" that sync should immediately undo
    VersionService.reset()
    readOrCreateConfigFile()
    log.info("Imported a backup from %s (%s)", source, "database only" if fromChat else "database, settings and key")
    return not fromChat
