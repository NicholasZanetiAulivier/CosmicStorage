-- CosmicStorage schema, version 4.
-- Since version 4 every part on Telegram is encrypted (services/CryptoService.py); sizes here are of the
-- unencrypted content.
-- Applied by DatabaseManager (src/services/DatabaseService.py); safe to run repeatedly.
-- The version number itself is stored in PRAGMA user_version by the application.
--
-- WARNING: there are no migrations. If an existing database does not match this file (or the version
-- number), the application DELETES it and creates a new one. Comments and layout do not count.
--
-- The file tree is an adjacency list: every row points at its parent directory.
-- Renaming or moving a directory therefore touches exactly one row, and the
-- absolute path of any node is computed on demand with a recursive query.

CREATE TABLE IF NOT EXISTS nodes (
    id            INTEGER PRIMARY KEY,
    parent_id     INTEGER REFERENCES nodes(id) ON DELETE CASCADE,
    name          TEXT    NOT NULL COLLATE NOCASE,   -- case-insensitive, like Windows Explorer
    is_directory  INTEGER NOT NULL DEFAULT 0 CHECK (is_directory IN (0, 1)),
    size_bytes    INTEGER NOT NULL DEFAULT 0 CHECK (size_bytes >= 0),  -- files only; kept in sync by triggers
    mime_type     TEXT,                              -- files only, NULL when unknown
    sha256        TEXT,                              -- files only: SHA-256 of the whole content, lowercase hex
    created_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),  -- UTC, ISO 8601
    modified_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),

    -- Names are unique per directory. Because the root row exists (below) parent_id is never
    -- NULL for real nodes, so this constraint works (SQLite treats NULLs as distinct in UNIQUE).
    -- It also creates the (parent_id, name) index that serves "list a directory" and lookups.
    UNIQUE (parent_id, name),

    CHECK (
        -- the single root directory
        (id = 1 AND parent_id IS NULL AND name = '' AND is_directory = 1)
        OR
        -- everything else
        (id <> 1 AND parent_id IS NOT NULL AND id <> parent_id
            AND name <> '' AND name NOT IN ('.', '..')
            AND instr(name, '/') = 0 AND instr(name, char(92)) = 0)
    ),
    CHECK (is_directory = 0 OR (size_bytes = 0 AND mime_type IS NULL)),
    -- every file has a checksum, a directory never has one
    CHECK (
        (is_directory = 1 AND sha256 IS NULL)
        OR
        (is_directory = 0 AND sha256 IS NOT NULL AND length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*')
    )
);

INSERT OR IGNORE INTO nodes (id, parent_id, name, is_directory) VALUES (1, NULL, '', 1);

CREATE TABLE IF NOT EXISTS file_parts (
    file_id            INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    part_order         INTEGER NOT NULL CHECK (part_order >= 1),
    tg_file_id         TEXT    NOT NULL,   -- Telegram file_id, used to download the part
    tg_file_unique_id  TEXT    NOT NULL,
    tg_message_id      INTEGER,            -- lets a part be removed from the chat later
    size_bytes         INTEGER NOT NULL CHECK (size_bytes > 0),

    PRIMARY KEY (file_id, part_order)      -- also the index for "all parts of a file, in order"
) WITHOUT ROWID;

-- A node's parent must be a directory.
CREATE TRIGGER IF NOT EXISTS nodes_parent_is_dir_insert
BEFORE INSERT ON nodes WHEN NEW.parent_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'parent must be an existing directory')
    WHERE NOT EXISTS (SELECT 1 FROM nodes WHERE id = NEW.parent_id AND is_directory = 1);
END;

CREATE TRIGGER IF NOT EXISTS nodes_parent_is_dir_update
BEFORE UPDATE OF parent_id ON nodes WHEN NEW.parent_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'parent must be an existing directory')
    WHERE NOT EXISTS (SELECT 1 FROM nodes WHERE id = NEW.parent_id AND is_directory = 1);
END;

-- A directory cannot be moved into itself or one of its own descendants.
CREATE TRIGGER IF NOT EXISTS nodes_no_cycles
BEFORE UPDATE OF parent_id ON nodes WHEN NEW.parent_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'cannot move a directory into itself or its descendants')
    WHERE EXISTS (
        WITH RECURSIVE ancestors(id) AS (
            SELECT NEW.parent_id
            UNION ALL
            SELECT n.parent_id FROM nodes n JOIN ancestors a ON n.id = a.id
            WHERE n.parent_id IS NOT NULL
        )
        SELECT 1 FROM ancestors WHERE id = OLD.id
    );
END;

CREATE TRIGGER IF NOT EXISTS nodes_protect_root
BEFORE DELETE ON nodes WHEN OLD.id = 1
BEGIN
    SELECT RAISE(ABORT, 'the root directory cannot be deleted');
END;

-- Renaming or moving a node bumps modified_at.
CREATE TRIGGER IF NOT EXISTS nodes_touch
AFTER UPDATE OF name, parent_id ON nodes
BEGIN
    UPDATE nodes SET modified_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE id = NEW.id;
END;

-- Parts only belong to files, and a file's size_bytes is always the sum of its parts.
CREATE TRIGGER IF NOT EXISTS file_parts_files_only
BEFORE INSERT ON file_parts
BEGIN
    SELECT RAISE(ABORT, 'parts can only belong to files')
    WHERE NOT EXISTS (SELECT 1 FROM nodes WHERE id = NEW.file_id AND is_directory = 0);
END;

CREATE TRIGGER IF NOT EXISTS file_parts_size_insert
AFTER INSERT ON file_parts
BEGIN
    UPDATE nodes SET size_bytes = size_bytes + NEW.size_bytes WHERE id = NEW.file_id;
END;

CREATE TRIGGER IF NOT EXISTS file_parts_size_delete
AFTER DELETE ON file_parts
BEGIN
    UPDATE nodes SET size_bytes = size_bytes - OLD.size_bytes WHERE id = OLD.file_id;
END;
