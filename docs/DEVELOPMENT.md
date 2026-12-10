# Development guide

> **AI-generated documentation.** Written by Claude (Anthropic's AI assistant) on 2026-12-10 from reading the
> source code; not reviewed line by line by a human and not verified by running the app. The code is the final
> authority. See [README.md](README.md) for the full notice.

## Set up and run

```
python -m pip install -r requirements.txt     # PySide6, requests
python src                                    # from the project root
```

* Python **3.10+** (the code uses `match`, `X | None` annotations and `str.removeprefix`).
* **The working directory must be the project root** (the folder containing `src/` and `res/`). In development
  `bundleDir()` and `dataDir()` are both `os.path.abspath(os.curdir)`, so running from elsewhere cannot find `res/` and
  would create `config.ini`/`db.sqlite3` in the wrong place.
* You need a Telegram bot token (from @BotFather) and the id of a chat the bot can post into. For local mode you also need
  API ID/Hash, the `telegram-bot-api` binary and the one-time `/logOut`. See [LOCAL_BOT_API.md](LOCAL_BOT_API.md).
  Cloud mode needs only the token and chat id, so use it for most development.
* `COSMICSTORAGE_LOG_LEVEL=DEBUG` for chatty logs. In a normal dev run logs go to the terminal.
* There is **no automated test suite** in the repository. Testing is manual; a checklist for the upload/server path is at the
  end of [LOCAL_BOT_API.md](LOCAL_BOT_API.md). Note that point 4 there (download verification) is marked as not yet verified.

### Safe experimentation

* Use a **separate throw-away bot and chat** and keep a copy of `db.sqlite3` before experiments. The app never deletes
  anything from Telegram, but it does overwrite nothing on disk either, so the main risks are a corrupted/lost index and
  orphaned messages.
* `config.ini` and `db.sqlite3` are created in the project root; do not commit them (they contain secrets / your index).

## Build an executable (Windows)

Command in the [README](../README.md#build-an-exe-windows) and in [LOCAL_BOT_API.md](LOCAL_BOT_API.md). The points that matter
for the code:

* `--paths src` (src is the import root) and `--add-data "res;res"` (everything under `res/` must be bundled).
* `--add-binary "bin/telegram-bot-api.exe;bin"` for local mode; omit it for a cloud-only build.
* In a frozen build `res/` is read from `sys._MEIPASS`, but `config.ini`, `db.sqlite3`, `bin/` and `botapi/` live in
  **`%LocalAppData%\CosmicStorage`** (`core/paths.py` `dataDir()`), because the app is installed under Program Files, which is not
  writable for normal users. Data an older build left next to the exe is moved there on first start.
* `--noconsole` builds have no stdout; the logger then installs a `NullHandler`.

## Release build (GitHub Actions)

`.github/workflows/build-windows.yml` builds on `windows-latest`: PyInstaller (`CosmicStorage.exe`, one-folder build) -> zip -> setup wizard
(`CosmicStorage-<version>-win64-setup.exe`, Inno Setup, `installer/CosmicStorage.iss`). It runs on `v*` tags (and attaches the zip and the setup to a GitHub Release), on manual runs, and on
pull requests that touch the build inputs.

* **Version** comes from the tag (`v1.2.3` -> `1.2.3`), the manual input, or `0.0.<run number>`.
* **Local server binary**: `bin/telegram-bot-api.exe` from the repository (and any `.dll` beside it) is bundled with
  `--add-binary ...;bin`, so local mode works out of the box. The build fails if the file is missing or suspiciously small
  (for example an un-fetched Git LFS pointer; the checkout step enables LFS).
* **User data is never packaged.** `config.ini` and `db.sqlite3` are created by the app in `%LocalAppData%\CosmicStorage`, are not in the setup,
  and are therefore left alone by upgrades and uninstalls. The workflow's test step installs the setup silently, uninstalls it,
  and checks that a `config.ini` in the data folder survived.
* **Per-machine install** into `C:\Program Files\CosmicStorage` (asks for admin rights); the test step checks that
  `CosmicStorage.exe` lands there.
* **Never change `AppId`** in the `.iss`; it is what lets a new setup upgrade an older install in place. An install made
  with the old MSI is not recognised by the setup, so uninstall it first.

## Conventions

These come from the docstrings in `__main__.py`, `DatabaseService.py` and `paths.py`:

1. Keep `.ui` files editable in Qt Designer; build layout there, wire behaviour in Python. Look widgets up by `objectName`.
2. **No SQL outside `DatabaseManager`.** Add a method there.
3. **Never share a sqlite3 connection between threads.** Every thread creates its own `DatabaseManager()`.
4. Long work runs in a `QRunnable` on a `QThreadPool` and reports through Qt signals. Do not touch widgets from a worker.
5. Reference files in `res/` only through `resPath()` / `toResPath()`; write runtime files only into `dataDir()`.
6. Log with `core.logger.getLogger(topic)`; `%`-style arguments; never log the bot token, `config.ini` values or Bot API URLs.
7. Naming style in the code base: `camelCase` functions and methods, `PascalCase` modules for classes, comments written as
   `#text` with no space after the hash. Follow the surrounding file.
8. Qt integer signals are 32-bit: use `Signal(object)` for byte counts.

## Recipes

### Add a database column or table
Follow "How to change the schema" in [DATABASE.md](DATABASE.md#how-to-change-the-schema). The key trap: `schema.sql` is only
*applied* on fresh or legacy-v1 databases, so existing v2 databases need explicit migration code and a version bump.

### Add an explorer action (button, shortcut, menu entry)
1. If it needs data changes, add a `DatabaseManager` method (one transaction via `transaction()`).
2. Add the handler on `ExplorerWidget`. Start with the guards used elsewhere: `if self.busy or self.renamingId is not None: return`.
3. Wire it: a toolbar button needs an `objectName` in `explorer.ui`; shortcuts are `QShortcut(..., self.page or self.table)`;
   add it to `showContextMenu` with the `add(...)` helper so it is disabled while busy.
4. After changing data call `loadFileList(selectId=...)`.
5. Surface problems with `QMessageBox` and log them; user-facing error text can use `describeError(e)`.

### Add a new screen
1. Create `res/ui/<name>.ui` in Designer.
2. Write a wrapper class that receives the loaded form and `sendSignal`.
3. Add a `Signals` member in `core/signals.py`, load the screen in `Application.__init__` via `loadUiFile(toResPath(...))`, and handle
   the signal in the `match` in `Application.signal()`.

### Add a long-running operation
Model it on `DownloadWorker`: a `QRunnable` with its own `DatabaseManager`/`TelegramManager`, a signals object, a
`threading.Event` for cancel (also call `tg.abort()`), a result dataclass, and a `finished` signal that is **always** emitted
(use `try/finally` in `run()`). Reusing the progress dialog requires the same signal names and signatures.

### Change the part size
`LOCAL_PART_SIZE` / `CLOUD_PART_SIZE` in `TelegramManager.py`. Existing files keep the sizes they were uploaded with, since each
`file_parts` row stores its size. Do not raise `CLOUD_PART_SIZE` above 20 MB: the hosted API refuses to download bigger
parts, which would make new uploads impossible to fetch back. The download worker already refuses over-20 MB parts in cloud mode.

### Implement "delete from Telegram too" (roadmap item 3)
`tg_message_id` is already stored, so the Bot API `deleteMessage` can be used. Beware: copies share messages (see
[DATABASE.md](DATABASE.md#move-and-copy-_transfer)), so only delete a message when no other `file_parts` row references it. Messages from before the
v1-to-v2 migration have `tg_message_id = NULL` and cannot be deleted this way. The Bot API also limits deleting old messages
(check the current Telegram documentation).

## Known quirks and traps

These were noticed while reading the code; none have been confirmed by running the app.

| Where | What to know |
|---|---|
| `ExplorerWidget` class body | `db` and `tg` are created at **import** time. Importing the module opens (and may migrate) the database, which is why `__main__.py` imports the GUI lazily. Tests or tools that import it get that side effect. |
| `ExplorerWidget.show()` | Polls `getMe` up to 100 times on the **GUI thread** (the window freezes). It re-raises `BotApiError`; neither `show()` nor `Application.signal()` catches it, so a missing server binary surfaces as an uncaught exception in a Qt slot. |
| Start-up screen | Does not check the token or chat id; a wrong value shows up as the explorer failing to connect, or as failing uploads (`sendDocument` returns `None`, logged as "Telegram sendDocument failed"). |
| Cancelled / failed uploads | Their already-sent parts stay in the chat unreferenced. Deleting also leaves messages. No cleanup tool yet. |
| `backupDatabase()` | Copies the live database file by reading it directly; backups accumulate in the chat and there is no restore UI. It runs only if the explorer was connected when the app quit. |
| Cloud downloads | A file with any part over 20 MB (uploaded in local mode) cannot be downloaded in cloud mode. |
| Local downloads | `getFile` blocks until the server has fetched the whole part; there are no timeouts, and progress is shown as "waiting". The first download moves the part out of the server's cache. |
| SQLite `NOCASE` | Folds only ASCII case, so `é`/`É` are different names. |
| Name length / characters | The database allows names the local OS may not (`:` `?` on Windows, etc.). `safeName()` sanitises on download; upload of such names is only limited by what the source file system allowed. |
| Fixed window sizes | `loadUiFile` locks the size; the explorer cannot be resized. |
| `Application` class attributes | `loader`, `startUpWidget`, `explorerWidget` are class-level defaults replaced per instance; `__del__` deletes the class attributes. Only one `Application` is expected. |
| `StartUpWidget.__init__` | Contains commented-out `PASSWORD_HASH` code from an earlier idea; there is no password protection. |

### Code that appears unused (as of this writing)

Found by searching the sources for call sites; double-check before removing:

* `core/config.py`: `writeConfigFile()` and `configPath()` (the docstrings call them legacy).
* `services/TelegramManager.py`: `getChat()` and `sendMessage()`.
* `services/DatabaseService.py`: `runQuery()`, `getDirectorySize()`, `addFile()` and `addFiles()` (uploads use `addTree()`).
* `DownloadSignals.committing` exists so the dialogs can treat both workers alike (its own comment says "unused"); only the upload
  worker emits `committing`.

## Where to look when something breaks

| Symptom | Start here |
|---|---|
| Explorer never opens / "unable to be accessed" | Log lines from topic `telegram`; in local mode `botapi/server.log`; check token, `/logOut` + 10 min wait, network. 401/404 in local mode usually means the `/logOut` step is missing. |
| "`telegram-bot-api` was not found" | `BotApiServer.findExecutable()` search order in [LOCAL_BOT_API.md](LOCAL_BOT_API.md). |
| Start-up screen keeps appearing | Local mode is on (default) but API ID/Hash missing: fill them or untick the box. |
| Upload "Telegram rejected part" | Topic `telegram` log shows the HTTP status and the first 300 characters of the body. Check part size vs. mode and the chat id. |
| Download "database is missing parts" | The `file_parts` rows for that node are incomplete or sizes do not add up; inspect with `sqlite3 db.sqlite3` (`SELECT * FROM file_parts WHERE file_id = ?`). |
| Stale or huge `botapi/` folder | Use **Clean temp files** in the download dialog (local mode) or delete the cache folders; never delete the server's `td.binlog`. |
| Database error on start after upgrading | Migration is transactional and keeps `db.sqlite3.v1.bak`. Restore it and check the log topic `db`. |

## Roadmap

The ideas (encryption, checksums, real deletion, restore, resume, queue, preview, trash, export...) are listed with rationale in the
project [README](../README.md#roadmap--feature-ideas). The README suggests starting with encryption design, checksums, and real
deletion/orphan cleanup, because encryption in particular affects how data is stored from the beginning.
