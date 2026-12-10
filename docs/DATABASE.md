# Database

> **AI-generated documentation.** Written by Claude (Anthropic's AI assistant) on 2026-12-10 from reading the
> source code; not reviewed line by line by a human and not verified by running the app. The code is the final
> authority. See [README.md](README.md) for the full notice.

All SQL lives in `src/services/DatabaseService.py` (class `DatabaseManager`). The DDL is in `res/sql/schema.sql`.
Current schema version: **2**, stored in `PRAGMA user_version`.

## Tables

```mermaid
erDiagram
    nodes ||--o{ nodes : "parent_id (ON DELETE CASCADE)"
    nodes ||--o{ file_parts : "file_id (ON DELETE CASCADE)"
    nodes {
        integer id PK
        integer parent_id FK
        text name "NOCASE, unique per parent"
        integer is_directory "0 or 1"
        integer size_bytes "files only, trigger-maintained"
        text mime_type "files only"
        text created_at "UTC ISO 8601"
        text modified_at "UTC ISO 8601"
    }
    file_parts {
        integer file_id PK
        integer part_order PK "1-based"
        text tg_file_id "used to download"
        text tg_file_unique_id
        integer tg_message_id "nullable"
        integer size_bytes "> 0"
    }
```

### `nodes`: the file tree (adjacency list)

* One row per file or folder; `parent_id` points at the parent folder.
* **Root:** `id = 1`, `parent_id IS NULL`, `name = ''`, folder. It is inserted by the schema and protected by a trigger.
* **Paths are never stored.** `getPath(id)` builds `/a/b/c.txt` with a recursive CTE. Renaming or moving a folder is
  therefore one `UPDATE` on one row.
* **Names** are `COLLATE NOCASE` and `UNIQUE (parent_id, name)`, so `Photos` and `photos` clash, like on Windows. That
  unique constraint also provides the index used to list a folder.
* A `CHECK` forbids empty names, `.`/`..`, and names containing `/` or `\`. Folders must have `size_bytes = 0` and
  no `mime_type`.
* `created_at` is the upload time ("Date Added" in the UI); `modified_at` is bumped by trigger on rename/move.
  Both are UTC and formatted for display by `widgets.utils.formatTimestamp`.

### `file_parts`: the Telegram pieces

* Primary key `(file_id, part_order)`; the table is `WITHOUT ROWID`.
* `tg_file_id` is what `getFile` needs to download a part. `tg_message_id` is stored so a part could later be removed
  from the chat (it is nullable because version-1 data did not have it).
* Parts of a copied file are **duplicates of the original's rows** (same Telegram ids). See "Copy" below.

### Triggers (the invariants live here, not in Python)

| Trigger | Guarantees |
|---|---|
| `nodes_parent_is_dir_insert/update` | A node's parent must be a directory. |
| `nodes_no_cycles` | A folder cannot be moved into itself or a descendant. |
| `nodes_protect_root` | The root cannot be deleted. |
| `nodes_touch` | `modified_at` is updated when `name` or `parent_id` changes. |
| `file_parts_files_only` | Parts can only be attached to non-directory nodes. |
| `file_parts_size_insert/delete` | `nodes.size_bytes` always equals the sum of the file's parts. **Never write `size_bytes` of a file by hand**; insert parts and the trigger does it. |

`PRAGMA foreign_keys = ON` is set **per connection** in `createDB()`; without it the cascades do not work.
A custom SQL function `REGEXP` is also registered per connection (case-insensitive `re.search`; an invalid
half-typed pattern simply matches nothing).

## `DatabaseManager` API

Rows are returned as plain `dict`s with the `nodes` columns (search hits also get `location`).

| Group | Methods | Notes |
|---|---|---|
| Setup | `__init__`, `createDB`, `createTable`, `dbPath()` | Cheap when the schema is current. |
| Low level | `runQuery`, `transaction()`, `commit`, `rollback` | `transaction()` = `BEGIN IMMEDIATE`, commit on success, rollback on any exception. |
| Reading | `listChildren`, `search`, `getNode`, `getPath`, `resolvePath`, `isSameOrDescendant`, `getDirectorySize`, `getParts`, `topLevelNodes`, `nameExists` | `listChildren` orders folders first, then name. `search` is a name-only regex, limit 500, never returns the root. |
| Writing | `createDirectory`, `renameNode`, `addFile`, `addFiles`, `addTree`, `moveNodes`, `copyNodes`, `deleteNodes` | All run in one transaction each. |

`resolvePath(path, startId=1)` powers the editable path box: `/abs` starts at the root, `rel` at `startId`; `/` and `\`
both separate names; `.` is skipped; `..` goes up (the root stays the root); a file in the middle of a path returns `None`.

### Name collisions: the rules in one place

| Situation | Result |
|---|---|
| File inserted/moved/copied where the name exists | `name (2).ext`, `name (3).ext`, ... (`_uniqueName`) |
| Folder inserted/moved/copied where a **folder** of that name exists | **Merged** into it (`_folderSlot`) |
| Folder where a **file** of that name exists | `name (2)` (`_folderSlot`) |
| Copy a folder next to itself (same parent) | `name (2)` instead of merging |
| Rename onto an existing name | Refused by the UI (`ExplorerWidget.checkName`); the DB raises `sqlite3.IntegrityError` |

### Move and copy (`_transfer`)

* Items are reduced with `topLevelNodes` first: a selected folder already carries its contents, so selected
  descendants of another selected item are dropped.
* Everything is **one transaction**, but each item runs inside its own `SAVEPOINT`, so an unexpected `sqlite3.Error`
  blocks only that item (`MoveResult.blocked`), not the whole operation.
* Per item: root is blocked; a node already in the target is `unchanged` (move only); moving a folder into itself or a
  subfolder is blocked. `MoveBlocked` is raised only when the destination is not a folder.
* **Merging a folder** (`_moveOne`): the emptied source folder is first renamed to `\x01merging-<id>` so a child with the
  same name cannot collide with the folder being emptied (the `/A/A` to `/` case), then children are moved
  recursively and the source folder is deleted. It refuses to delete a folder that still has content, because
  deleting cascades.
* **Copy never re-uploads.** `_copyOne` inserts new nodes and copies the `file_parts` rows (including
  `tg_file_id` and `tg_message_id`). The tree is snapshotted *before* any write so a copy never picks up the copies it
  is making.

> **Important for any future "delete from Telegram":** several `file_parts` rows may reference the same Telegram
> message because of copies. A message may only be deleted from the chat when no other row refers to it.

### Delete

`deleteNodes` removes the `nodes` rows (children and `file_parts` follow through `ON DELETE CASCADE`). The Telegram
messages are **not** touched; they become orphans.

### Batch inserts used by uploads

* `addFile` / `addFiles`: one transaction, colliding names get `(2)` suffixes (also between files of the same batch).
* `addTree(parentId, folders, files)`: folders and files in one transaction. `folders` are tuples of keys leading from
  `parentId` (parents before children, last element is the name, or `(anything, name)` for a top-level one so two
  dropped folders with the same name stay distinct). `files` are `(folderKey, name, mime, parts)` with `()` meaning
  `parentId`. Existing folders are merged into. Backslashes are replaced by `_`.

## Migration (version 1 to 2)

`createTable()` runs when `user_version < 2`:

1. If `user_version == 0` and a table `files` exists, it is a v1 database: the file is copied to `db.sqlite3.v1.bak`.
2. In **one transaction**: old tables are renamed `legacy_files` / `legacy_file_parts`, the v2 schema is created,
   `_copyLegacyData()` copies the data, the legacy tables are dropped and `user_version` is set to 2. Any failure rolls
   everything back and re-raises.
3. Data mapping: old rowid *N* becomes node id *N+1* (id 1 is the new root); a NULL parent becomes the root; rows are
   processed by `(layer, rowid)` so parents come first; illegal characters in names become `_`; duplicates get
   `(2)` suffixes; naive local timestamps become UTC; the mime type is guessed from the name.
4. A fresh database simply runs the schema.

## How to change the schema

1. Edit `res/sql/schema.sql` and keep it **idempotent** (`IF NOT EXISTS`, `INSERT OR IGNORE`).
2. Bump `DatabaseManager.SCHEMA_VERSION` (and the "version N" comments in `schema.sql`, `README.md`).
3. Add a migration step in `createTable()` for existing databases. Today `createTable()` returns early when the
   version is current and only knows the v1 to v2 conversion, so a new version needs real migration code, not just a new
   DDL file: `CREATE TABLE IF NOT EXISTS` will not alter an existing table.
4. Keep the copy of the old file before touching it (as the v1 migration does).

## Things to keep in mind

* **Case-insensitivity** is by the column collation, so plain `WHERE name = ?` is already case-insensitive. SQLite's
  `NOCASE` only folds ASCII letters; non-ASCII names such as `É`/`é` are different names to the database.
* **Reads use `self.connection` directly; writes use `transaction()`.** `runQuery()` does not commit.
* `DatabaseManager.__del__` rolls back and closes the connection. Close on the creating thread.
* The size shown for a folder is not stored; `getDirectorySize()` computes it recursively on demand.
* `modified_at` exists and is maintained but the explorer currently shows only `created_at`.
