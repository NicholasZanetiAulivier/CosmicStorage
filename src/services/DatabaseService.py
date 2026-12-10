"""The ONLY place that talks to SQLite. Everything else calls DatabaseManager methods.

DATA MODEL (full DDL + comments in res/sql/schema.sql)
  nodes       one row per file OR directory, as a tree: parent_id -> parent directory.
              id 1 is the root directory (name '', parent NULL). Names are unique per directory
              and case-insensitive. Files carry size_bytes (sum of their parts) and mime_type.
  file_parts  the Telegram pieces of a file: (file_id, part_order) -> tg_file_id, size, ...

CONVENTIONS
  * Paths are never stored; getPath(id) builds '/a/b/c.txt' with a recursive query, so
    renaming/moving a directory is a single UPDATE on its row.
  * Writes go through transaction() (see addFile/createDirectory); reads use self.connection directly.
  * Rows are returned as plain dicts with the column names of `nodes` (+ 'location' for search hits).
  * A sqlite3 connection cannot be used from two threads: the GUI thread has one
    DatabaseManager (ExplorerWidget.db), each upload worker creates its own.
  * Schema changes: edit res/sql/schema.sql (keep it idempotent), bump SCHEMA_VERSION, and add a
    migration step in createTable() if existing databases need converting.
  * The database file is the only index of what is stored on Telegram; losing it loses the file list.
    ExplorerWidget.backupDatabase() uploads a copy to the chat on quit.
  * Upgrading: a version-1 database (tables `files`/`file_parts`) is migrated to version 2 on first open;
    the original is kept as db.sqlite3.v1.bak.
"""
import mimetypes
import re
import shutil
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePath

from core.logger import getLogger
from core.paths import dataDir, resPath

log = getLogger("db")


@dataclass(frozen=True)
class FilePart:
    """One chunk of a file as stored on Telegram (up to ~2 GB in local mode, 20 MB in cloud mode)."""
    order: int              # 1-based position inside the file
    tgFileId: str
    tgUniqueId: str
    tgMessageId: int | None
    size: int               # bytes


class MoveBlocked(Exception):
    """The whole move is impossible (e.g. the destination is not a folder); str(e) can be shown to the user.
    Nothing was changed. Problems with single items are reported in MoveResult.blocked instead."""


@dataclass
class MoveResult:
    """What moveNodes / copyNodes did."""
    moved: int = 0                                          #selected items moved (or copied)
    unchanged: int = 0                                      #nodes that were already in the target directory (left alone)
    renamed: list[tuple[str, str]] = field(default_factory=list)   #(old name, new name) of files that got a ' (2)' suffix
    blocked: list[tuple[str, str]] = field(default_factory=list)   #(name, reason) of items that were NOT moved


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
        """Open the database (creating/upgrading it if needed). Cheap when the schema is current."""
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
        log.debug("Opened database %s", path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")      # per-connection setting
        self.connection.create_function("REGEXP", 2, _regexp, deterministic=True)
        return True

    def createTable(self):
        """Create the schema on a fresh database, or upgrade a version-1 database."""
        con = self.connection
        version = con.execute("PRAGMA user_version").fetchone()[0]
        if version >= DatabaseManager.SCHEMA_VERSION:
            return                      #up to date: nothing to do (the common case)

        hasLegacy = version == 0 and con.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'files'"
        ).fetchone() is not None

        if hasLegacy:
            #Keep a copy of the old file before touching it
            backup = DatabaseManager.dbPath().with_name(DatabaseManager.DB_FILE + '.v1.bak')
            shutil.copy2(DatabaseManager.dbPath(), backup)
            log.info("Old (version 1) database found, backed it up to %s and migrating...", backup)
        else:
            log.info("Creating database schema (version %d)", DatabaseManager.SCHEMA_VERSION)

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
            log.info("Database ready (schema version %d)", DatabaseManager.SCHEMA_VERSION)
        except BaseException:
            log.error("Database setup/migration failed, rolled back")
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.isolation_level = ""

    def _copyLegacyData(self):
        """Version 1 -> 2: copy old `legacy_files`/`legacy_file_parts` into nodes/file_parts.

        Old rowid N becomes node id N+1 (id 1 is the new root); a NULL parent becomes the root.
        Rows are processed by (layer, rowid) so parents are inserted before their children.
        Illegal names are cleaned and duplicates get ' (2)'-style suffixes.
        """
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
        log.info("Migrated %d old entries into the new tree", len(rows))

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
        """Run any SQL and return all rows. Does NOT commit: call commit() after writes
        (prefer the dedicated methods below / transaction() for writes)."""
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
        """Direct children of a directory, folders first, then by name (case-insensitive)."""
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

    def resolvePath(self, path: str, startId: int = 1) -> int | None:
        """Turn a typed path into a node id, or None if it does not exist.

        '/a/b' is absolute (starts at the root); 'a/b' starts at `startId`. Both '/' and '\\' separate names,
        '.' is skipped, '..' goes to the parent (the root has none, so it stays there). Names are matched
        case-insensitively. The result may be a file or a directory; the caller checks is_directory.
        """
        path = path.strip().replace("\\", "/")
        current = self.ROOT_ID if path.startswith("/") else startId
        names = [n.strip() for n in path.split("/") if n.strip() not in ("", ".")]
        for i, name in enumerate(names):
            if name == "..":
                row = self.connection.execute("SELECT parent_id FROM nodes WHERE id = ?", [current]).fetchone()
                current = row[0] if row and row[0] is not None else self.ROOT_ID
                continue
            row = self.connection.execute(
                "SELECT id, is_directory FROM nodes WHERE parent_id = ? AND name = ?", [current, name]   # NOCASE via column
            ).fetchone()
            if row is None or (not row["is_directory"] and i < len(names) - 1):    #missing, or a file in the middle ('/a.txt/b')
                return None
            current = row["id"]
        return current

    def isSameOrDescendant(self, nodeId: int, ancestorId: int) -> bool:
        """True if `nodeId` is `ancestorId` itself or lies anywhere below it."""
        return self.connection.execute(
            """
            WITH RECURSIVE up(id) AS (
                SELECT ?
                UNION ALL
                SELECT n.parent_id FROM nodes n JOIN up ON n.id = up.id WHERE n.parent_id IS NOT NULL
            )
            SELECT 1 FROM up WHERE id = ?
            """,
            [nodeId, ancestorId]
        ).fetchone() is not None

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

    def nameExists(self, parentId: int, name: str, excludeId: int | None = None) -> bool:
        """True if a file or directory called `name` (case-insensitive) is already in that directory.

        `excludeId` ignores that node, so renaming 'photos' to 'Photos' is not a clash with itself."""
        return self.connection.execute(
            "SELECT 1 FROM nodes WHERE parent_id = ? AND name = ? AND id <> ?", [parentId, name, excludeId or 0]
        ).fetchone() is not None

    def renameNode(self, nodeId: int, newName: str) -> None:
        """Rename a file or directory in place (one UPDATE; children and parts are untouched).

        Raises sqlite3.IntegrityError if the name is taken in that directory or not allowed
        (empty, '.', '..', contains a slash) and ValueError for the root. The trigger bumps modified_at."""
        if nodeId == self.ROOT_ID:
            raise ValueError("the root directory cannot be renamed")
        oldPath = self.getPath(nodeId)
        with self.transaction() as con:
            con.execute("UPDATE nodes SET name = ? WHERE id = ?", [newName, nodeId])
        log.info("Renamed %s to %s", oldPath, self.getPath(nodeId))

    def _folderSlot(self, parentId: int, name: str) -> tuple[int | None, str]:
        """Where a folder called `name` goes inside `parentId`: (id of the folder to merge into, its name), or
        (None, free name) to create/move one. A FILE with that name cannot be merged into, so 'name (2)' is tried."""
        candidate, n = name, 1
        while True:
            row = self.connection.execute(
                "SELECT id, is_directory FROM nodes WHERE parent_id = ? AND name = ?", [parentId, candidate]
            ).fetchone()
            if row is None:
                return None, candidate
            if row["is_directory"]:
                return row["id"], candidate
            n += 1
            candidate = f"{name} ({n})"

    def _insertFolder(self, con, parentId: int, name: str) -> int:
        return con.execute("INSERT INTO nodes (parent_id, name, is_directory) VALUES (?, ?, 1)", [parentId, name]).lastrowid

    def moveNodes(self, nodeIds: list[int], targetId: int) -> MoveResult:
        """Move files and/or directories into the directory `targetId` (drag & drop, cut + paste).

        Rules per item:
          * A FILE whose name is already used there gets a free ' (2)', ' (3)' ... name.
          * A DIRECTORY merges into a directory of the same name (its contents move there, by these same rules,
            and the emptied directory is removed).
          * A directory cannot be moved into itself or one of its own subdirectories (blocked).
          * A node that already lives in the target is left alone (counted in `unchanged`).
        Everything is one transaction; an unexpected database error blocks only the item it happened in.
        Raises MoveBlocked only when nothing can be moved at all (the target is not a folder).
        """
        return self._transfer(nodeIds, targetId, copy=False)

    def copyNodes(self, nodeIds: list[int], targetId: int) -> MoveResult:
        """Copy files and/or directories into the directory `targetId` (copy + paste). Same naming and merging
        rules as moveNodes, except that a directory pasted next to itself becomes 'name (2)'.

        Nothing is re-uploaded: a copy's file_parts point at the SAME Telegram messages as the original.
        (A future delete must not remove a message that another file_parts row still refers to.)
        """
        return self._transfer(nodeIds, targetId, copy=True)

    def topLevelNodes(self, nodeIds: list[int]) -> list[dict]:
        """The existing nodes among `nodeIds`, without those lying inside another one of them (a selected folder
        already takes its contents along)."""
        nodes = [n for n in map(self.getNode, dict.fromkeys(nodeIds)) if n is not None]
        return [n for n in nodes
                if not any(o["id"] not in (n["id"], self.ROOT_ID) and self.isSameOrDescendant(n["id"], o["id"])
                           for o in nodes)]

    def deleteNodes(self, nodeIds: list[int]) -> int:
        """Delete files and directories (with everything inside) from the index, all in one transaction.
        Returns how many of the given top-level items were deleted. The root is never deleted.

        Only the database rows go (file_parts follow by ON DELETE CASCADE). The messages stay in the Telegram chat."""
        with self.transaction() as con:
            nodes = [n for n in self.topLevelNodes(nodeIds) if n["id"] != self.ROOT_ID]
            for node in nodes:
                log.info("Deleting %s", self.getPath(node["id"]))
                con.execute("DELETE FROM nodes WHERE id = ?", [node["id"]])
        return len(nodes)

    def _transfer(self, nodeIds: list[int], targetId: int, copy: bool) -> MoveResult:
        verb = "copied" if copy else "moved"
        with self.transaction() as con:
            target = self.getNode(targetId)
            if target is None or not target["is_directory"]:
                raise MoveBlocked("The destination is not a folder.")
            result = MoveResult()
            nodes = self.topLevelNodes(nodeIds)
            #Read everything to be copied BEFORE writing, so a copy never picks up the copies being made
            snapshots = {n["id"]: self._snapshot(n) for n in nodes} if copy else {}
            for node in nodes:
                nodeId, name = node["id"], node["name"]
                if nodeId == self.ROOT_ID:
                    result.blocked.append(("/", f"The root folder cannot be {verb}."))
                    continue
                if not copy and node["parent_id"] == targetId:
                    result.unchanged += 1
                    continue
                if node["is_directory"] and self.isSameOrDescendant(targetId, nodeId):
                    result.blocked.append((name, f"A folder cannot be {verb} into itself or one of its own subfolders."))
                    continue
                oldPath = self.getPath(nodeId)
                renamedBefore = len(result.renamed)
                con.execute("SAVEPOINT transfer_one")
                try:
                    if not copy:
                        self._moveOne(con, node, targetId, result)
                    elif node["is_directory"] and node["parent_id"] == targetId:
                        free, n = name, 1
                        while self.nameExists(targetId, free):
                            n += 1
                            free = f"{name} ({n})"
                        self._copyOne(con, {**snapshots[nodeId], "name": free}, targetId, result)
                    else:
                        self._copyOne(con, snapshots[nodeId], targetId, result)
                except sqlite3.Error as e:
                    con.execute("ROLLBACK TO transfer_one")
                    con.execute("RELEASE transfer_one")
                    del result.renamed[renamedBefore:]
                    log.warning("%s could not be %s: %s", oldPath, verb, e)
                    result.blocked.append((name, f"Database error ({type(e).__name__})."))
                    continue
                con.execute("RELEASE transfer_one")
                result.moved += 1
                log.info("%s %s into %s", verb.capitalize(), oldPath, self.getPath(targetId))
        return result

    def _moveOne(self, con, node: dict, destId: int, result: MoveResult):
        name = node["name"]
        if node["is_directory"]:
            existing, newName = self._folderSlot(destId, name)
        else:
            existing, newName = None, self._uniqueName(destId, name)
        if existing is None:
            con.execute("UPDATE nodes SET parent_id = ?, name = ? WHERE id = ?", [destId, newName, node["id"]])
            if newName != name:
                result.renamed.append((name, newName))
            return
        #Merge. The old folder may sit INSIDE the destination ('/A/A' moved to '/'), so free its name first:
        #otherwise a child with the same name would collide with the very folder being emptied.
        con.execute("UPDATE nodes SET name = ? WHERE id = ?", [f"\x01merging-{node['id']}", node["id"]])
        for child in self.listChildren(node["id"]):
            self._moveOne(con, child, existing, result)
        if self.listChildren(node["id"]):       #deleting cascades, so never delete a folder that still has content
            raise sqlite3.IntegrityError("folder not empty after merging")
        con.execute("DELETE FROM nodes WHERE id = ?", [node["id"]])

    def _snapshot(self, node: dict) -> dict:
        """`node` plus everything below it ('children'), as it is now."""
        children = [self._snapshot(c) for c in self.listChildren(node["id"])] if node["is_directory"] else []
        return {**node, "children": children}

    def _copyOne(self, con, node: dict, destId: int, result: MoveResult):
        name = node["name"]
        if node["is_directory"]:
            existing, newName = self._folderSlot(destId, name)
            newId = existing or self._insertFolder(con, destId, newName)
            for child in node["children"]:
                self._copyOne(con, child, newId, result)
        else:
            newName = self._uniqueName(destId, name)
            newId = con.execute("INSERT INTO nodes (parent_id, name, is_directory, mime_type) VALUES (?, ?, 0, ?)",
                                [destId, newName, node["mime_type"]]).lastrowid
            con.execute(
                "INSERT INTO file_parts (file_id, part_order, tg_file_id, tg_file_unique_id, tg_message_id, size_bytes) "
                "SELECT ?, part_order, tg_file_id, tg_file_unique_id, tg_message_id, size_bytes "
                "FROM file_parts WHERE file_id = ?", [newId, node["id"]])
        if newName != name:
            result.renamed.append((name, newName))

    def createDirectory(self, parentId: int, name: str) -> int:
        """Raises sqlite3.IntegrityError if the name is taken or invalid."""
        with self.transaction() as con:
            dirId = con.execute(
                "INSERT INTO nodes (parent_id, name, is_directory) VALUES (?, ?, 1)", [parentId, name]
            ).lastrowid
        log.info("Directory created: %s", self.getPath(dirId))
        return dirId

    def addFile(self, parentId: int, name: str, mimeType: str | None, parts: list[FilePart]) -> int:
        """Register a fully uploaded file and its parts atomically.

        If the name is already used in that directory a free one is chosen ('a (2).txt').
        The file's size_bytes is filled in by the database from the parts.
        """
        with self.transaction() as con:
            fileId = self._insertFile(con, parentId, name, mimeType, parts)
        log.debug("Registered file id %d with %d part(s)", fileId, len(parts))
        return fileId

    def addFiles(self, parentId: int, files: list[tuple[str, str | None, list[FilePart]]]) -> list[int]:
        """Register several fully uploaded files in ONE transaction: all of them or none of them.

        `files` is a list of (name, mimeType, parts). Used by the upload batch, which only touches
        the database after every file is on Telegram, so a cancelled batch leaves no trace here.
        Names that collide (also between files of the same batch) get ' (2)'-style suffixes.
        Returns the new node ids in the same order.
        """
        with self.transaction() as con:
            ids = [self._insertFile(con, parentId, name, mime, parts) for name, mime, parts in files]
        log.debug("Registered %d file(s) in one transaction", len(ids))
        return ids

    def addTree(self, parentId: int, folders: list[tuple], files: list[tuple[tuple, str, str | None, list[FilePart]]]) -> list[int]:
        """Like addFiles, but also creates folders, all in ONE transaction.

        `folders` are tuples of keys leading from `parentId` to a folder, parents before children; the last key is
        the folder's name, or (anything, name) for a top-level one. `files` is a list of (folder, name, mimeType, parts),
        folder () meaning `parentId`. A folder that already exists (case-insensitive) is merged into; only files get
        ' (2)' names. If a FILE has the folder's name, the folder uses 'name (2)'. Returns the new FILE ids.
        """
        with self.transaction() as con:
            ids = {(): parentId}
            for folder in folders:
                last = folder[-1]
                name = last[1] if isinstance(last, tuple) else last
                name = name.replace("\\", "_")       #legal in a Linux file name, not in the database
                parent = ids[folder[:-1]]
                existing, name = self._folderSlot(parent, name)
                ids[folder] = existing or self._insertFolder(con, parent, name)
            fileIds = [self._insertFile(con, ids[folder], name.replace("\\", "_"), mime, parts)
                       for folder, name, mime, parts in files]
        log.debug("Registered %d file(s) across %d folder(s) in one transaction", len(fileIds), len(folders))
        return fileIds

    def _insertFile(self, con, parentId: int, name: str, mimeType: str | None, parts: list[FilePart]) -> int:
        """The INSERTs behind addFile/addFiles. Must be called inside transaction()."""
        finalName = self._uniqueName(parentId, name)
        if finalName != name:
            log.info("Name '%s' already exists in that directory, using '%s'", name, finalName)
        fileId = con.execute(
            "INSERT INTO nodes (parent_id, name, is_directory, mime_type) VALUES (?, ?, 0, ?)",
            [parentId, finalName, mimeType]
        ).lastrowid
        con.executemany(
            "INSERT INTO file_parts (file_id, part_order, tg_file_id, tg_file_unique_id, tg_message_id, size_bytes) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [(fileId, p.order, p.tgFileId, p.tgUniqueId, p.tgMessageId, p.size) for p in parts]
        )
        return fileId
