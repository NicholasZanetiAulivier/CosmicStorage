import mimetypes
import re
import shutil
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePath

from core.paths import dataDir, resPath


@dataclass(frozen=True)
class FilePart:
    """One <50 MB chunk of a file as stored on Telegram."""
    order: int              # 1-based position inside the file
    tgFileId: str
    tgUniqueId: str
    tgMessageId: int | None
    size: int               # bytes


def _regexp(pattern, item):
    if item is None:
        return False
    try:
        return re.search(pattern, item, re.IGNORECASE) is not None
    except re.error:        # half-typed pattern in the search box
        return False


class DatabaseManager:

    DB_FILE = 'db.sqlite3'
    SCHEMA_FILE = 'sql/schema.sql'
    SCHEMA_VERSION = 2
    ROOT_ID = 1

    # ------------------------------------------------------------------ setup

    @staticmethod
    def dbPath() -> Path:
        return dataDir() / DatabaseManager.DB_FILE

    def __init__(self):
        self.connection = None
        self.createDB()
        self.createTable()

    def __del__(self):
        if self.connection is not None:
            self.connection.rollback()
            self.connection.close()

    def createDB(self):
        path = DatabaseManager.dbPath()
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")      # per-connection setting
        self.connection.create_function("REGEXP", 2, _regexp, deterministic=True)
        return True

    def createTable(self):
        """Create the schema on a fresh database, or upgrade a version-1 database."""
        con = self.connection
        version = con.execute("PRAGMA user_version").fetchone()[0]
        if version >= DatabaseManager.SCHEMA_VERSION:
            return

        hasLegacy = version == 0 and con.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'files'"
        ).fetchone() is not None

        if hasLegacy:
            backup = DatabaseManager.dbPath().with_name(DatabaseManager.DB_FILE + '.v1.bak')
            shutil.copy2(DatabaseManager.dbPath(), backup)

        with open(resPath(DatabaseManager.SCHEMA_FILE), encoding='utf-8') as f:
            schema = f.read()

        prelude = "BEGIN;\n"
        if hasLegacy:
            prelude += (
                "DROP INDEX IF EXISTS files_search;\n"
                "ALTER TABLE file_parts RENAME TO legacy_file_parts;\n"
                "ALTER TABLE files RENAME TO legacy_files;\n"
            )

        # Everything (rename, new schema, data copy, version bump) is one transaction.
        con.isolation_level = None          # we control BEGIN/COMMIT ourselves in here
        try:
            con.executescript(prelude + schema)
            if hasLegacy:
                self._copyLegacyData()
            con.execute(f"PRAGMA user_version = {DatabaseManager.SCHEMA_VERSION}")
            con.execute("COMMIT")
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.isolation_level = ""

    def _copyLegacyData(self):
        con = self.connection
        rows = con.execute(
            "SELECT rowid, name, parent_id, created_at, is_directory FROM legacy_files ORDER BY layer, rowid"
        ).fetchall()

        taken: dict[int, set[str]] = {}     # names already used per new parent id
        for r in rows:
            newId = r["rowid"] + 1          # id 1 is the root
            parent = DatabaseManager.ROOT_ID if r["parent_id"] is None else r["parent_id"] + 1
            isDir = 1 if r["is_directory"] else 0

            name = str(r["name"]).replace('/', '_').replace('\\', '_').strip() or '_'
            if name in ('.', '..'):
                name = '_'
            used = taken.setdefault(parent, set())
            candidate, n = name, 1
            while candidate.casefold() in used:
                n += 1
                candidate = self._numberedName(name, n)
            used.add(candidate.casefold())

            stamp = self._legacyTimestamp(r["created_at"])
            con.execute(
                "INSERT INTO nodes (id, parent_id, name, is_directory, mime_type, created_at, modified_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [newId, parent, candidate, isDir,
                 None if isDir else mimetypes.guess_type(candidate)[0], stamp, stamp]
            )

        # The size trigger fills nodes.size_bytes while these rows are inserted.
        con.execute(
            "INSERT INTO file_parts (file_id, part_order, tg_file_id, tg_file_unique_id, size_bytes) "
            "SELECT file_id + 1, part_order, part_id, part_unique_id, size_bytes "
            "FROM legacy_file_parts ORDER BY file_id, part_order"
        )
        con.execute("DROP TABLE legacy_file_parts")
        con.execute("DROP TABLE legacy_files")

    @staticmethod
    def _legacyTimestamp(value) -> str:
        try:
            when = datetime.fromisoformat(str(value))       # old rows: naive local time
            when = when.astimezone(timezone.utc)
        except ValueError:
            when = datetime.now(timezone.utc)
        return when.strftime('%Y-%m-%dT%H:%M:%S.') + f"{when.microsecond // 1000:03d}Z"

    # -------------------------------------------------------------- low level

    def runQuery(self, query: str, args: tuple = None):
        cursor = self.connection.cursor()
        try:
            if args is None:
                cursor.execute(query)
            else:
                cursor.execute(query, args)
        except sqlite3.Error as e:
            raise RuntimeError(f"Failed to run query {query}: {e}") from e
        return cursor.fetchall()

    @contextmanager
    def transaction(self):
        """Write lock up front, commit on success, roll back on any error."""
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self.connection
        except BaseException:
            self.connection.rollback()
            raise
        else:
            self.connection.commit()

    def commit(self):
        self.connection.commit()

    def rollback(self):
        self.connection.rollback()

    # ---------------------------------------------------------------- reading

    _NODE_COLUMNS = "id, parent_id, name, is_directory, size_bytes, mime_type, created_at, modified_at"

    def listChildren(self, parentId: int) -> list[dict]:
        """Directory contents, folders first, then by name (case-insensitive)."""
        rows = self.connection.execute(
            f"SELECT {self._NODE_COLUMNS} FROM nodes WHERE parent_id = ? ORDER BY is_directory DESC, name",
            [parentId]
        ).fetchall()
        return [dict(r) for r in rows]

    def search(self, pattern: str, limit: int = 500) -> list[dict]:
        """Regex search over names in the whole tree; each hit gets a 'location' (its folder's path)."""
        rows = self.connection.execute(
            f"SELECT {self._NODE_COLUMNS} FROM nodes WHERE id <> ? AND name REGEXP ? ORDER BY name LIMIT ?",
            [self.ROOT_ID, pattern, limit]
        ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            d["location"] = self.getPath(d["parent_id"])
            result.append(d)
        return result

    def getNode(self, nodeId: int) -> dict | None:
        row = self.connection.execute(
            f"SELECT {self._NODE_COLUMNS} FROM nodes WHERE id = ?", [nodeId]
        ).fetchone()
        return dict(row) if row else None

    def getPath(self, nodeId: int) -> str:
        """Absolute path such as '/Photos/2024/cat.jpg'; the root is '/'."""
        names = self.connection.execute(
            """
            WITH RECURSIVE up(id, parent_id, name, depth) AS (
                SELECT id, parent_id, name, 0 FROM nodes WHERE id = ?
                UNION ALL
                SELECT n.id, n.parent_id, n.name, up.depth + 1 FROM nodes n JOIN up ON n.id = up.parent_id
            )
            SELECT name FROM up WHERE id <> ? ORDER BY depth DESC
            """,
            [nodeId, self.ROOT_ID]
        ).fetchall()
        return '/' + '/'.join(r[0] for r in names)

    def getDirectorySize(self, directoryId: int) -> int:
        """Total bytes of every file below a directory (recursive)."""
        return self.connection.execute(
            """
            WITH RECURSIVE sub(id) AS (
                SELECT ?
                UNION ALL
                SELECT n.id FROM nodes n JOIN sub ON n.parent_id = sub.id
            )
            SELECT COALESCE(SUM(size_bytes), 0) FROM nodes WHERE id IN sub
            """,
            [directoryId]
        ).fetchone()[0]

    def getParts(self, fileId: int) -> list[FilePart]:
        rows = self.connection.execute(
            "SELECT part_order, tg_file_id, tg_file_unique_id, tg_message_id, size_bytes "
            "FROM file_parts WHERE file_id = ? ORDER BY part_order",
            [fileId]
        ).fetchall()
        return [FilePart(r[0], r[1], r[2], r[3], r[4]) for r in rows]

    # ---------------------------------------------------------------- writing

    def _uniqueName(self, parentId: int, name: str) -> str:
        """'a.txt' -> 'a (2).txt' -> 'a (3).txt' ... until it is free in that directory."""
        candidate, n = name, 1
        while self.connection.execute(
            "SELECT 1 FROM nodes WHERE parent_id = ? AND name = ?", [parentId, candidate]   # NOCASE via column
        ).fetchone():
            n += 1
            candidate = self._numberedName(name, n)
        return candidate

    @staticmethod
    def _numberedName(name: str, n: int) -> str:
        p = PurePath(name)
        return f"{p.stem} ({n}){p.suffix}"

    def createDirectory(self, parentId: int, name: str) -> int:
        """Raises sqlite3.IntegrityError if the name is taken or invalid."""
        with self.transaction() as con:
            return con.execute(
                "INSERT INTO nodes (parent_id, name, is_directory) VALUES (?, ?, 1)", [parentId, name]
            ).lastrowid

    def addFile(self, parentId: int, name: str, mimeType: str | None, parts: list[FilePart]) -> int:
        """Register a fully uploaded file and its parts atomically.

        If the name is already used in that directory a free one is chosen ('a (2).txt').
        The file's size_bytes is filled in by the database from the parts.
        """
        with self.transaction() as con:
            fileId = con.execute(
                "INSERT INTO nodes (parent_id, name, is_directory, mime_type) VALUES (?, ?, 0, ?)",
                [parentId, self._uniqueName(parentId, name), mimeType]
            ).lastrowid
            con.executemany(
                "INSERT INTO file_parts (file_id, part_order, tg_file_id, tg_file_unique_id, tg_message_id, size_bytes) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(fileId, p.order, p.tgFileId, p.tgUniqueId, p.tgMessageId, p.size) for p in parts]
            )
            return fileId
