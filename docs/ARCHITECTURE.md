# Architecture

> **AI-generated documentation.** Written by Claude (Anthropic's AI assistant) on 2026-12-10 from reading the
> source code; not reviewed line by line by a human and not verified by running the app. The code is the final
> authority. See [README.md](README.md) for the full notice.

## Layers

```mermaid
flowchart TD
    main["__main__.py<br/>entry point"] --> app["widgets/GuiApplication.py<br/>Application (QApplication)"]
    app --> start["StartUpWidget<br/>screen 1: credentials"]
    app --> explorer["ExplorerWidget<br/>screen 2: file table"]
    explorer -->|"pool threads"| up["UploadWorker"]
    explorer -->|"pool threads"| down["DownloadWorker"]
    explorer --> db["services/DatabaseService.py<br/>DatabaseManager (all SQL)"]
    up --> db
    down --> db
    up --> tg["services/TelegramManager.py<br/>Bot API client"]
    down --> tg
    explorer --> tg
    tg --> srv["services/BotApiServer.py<br/>local telegram-bot-api child process"]
    start --> cfg["core/config.py<br/>config.ini"]
    tg --> cfg
    db --> paths["core/paths.py"]
    cfg --> paths
```

Rules the code follows (stated in `__main__.py`'s docstring):

* **UI code never writes SQL.** Add a method to `DatabaseManager` instead.
* **`core/` has no Qt imports** (the logger and paths modules also have no project imports), so every layer may use it.
* **`src/` is the import root.** Modules import as `core.x`, `services.x`, `widgets.x`. This is why PyInstaller needs
  `--paths src`.
* The widgets are **plain Python objects that wrap a QWidget loaded from a `.ui` file**, not QWidget subclasses
  (`QUiLoader` forms cannot be subclassed). Child widgets are found by Designer `objectName`.

## Module map

| Path | Role |
|---|---|
| `src/__main__.py` | Entry point; its docstring is the original developer overview. |
| `src/core/config.py` | `config.ini` read/write (`configparser`). Module-global `configuration`. |
| `src/core/logger.py` | `getLogger(topic)`; masks bot tokens in every line. |
| `src/core/paths.py` | `bundleDir()`, `dataDir()`, `resPath()`, `isFrozen()` (dev vs PyInstaller). |
| `src/core/signals.py` | `Signals` enum: events the screens send to `Application`. |
| `src/services/DatabaseService.py` | `DatabaseManager`, `FilePart`, `MoveResult`, `MoveBlocked`. The only SQL. |
| `src/services/TelegramManager.py` | Thin Bot API client: send/get documents, abort, part sizes. |
| `src/services/BotApiServer.py` | Finds/downloads/starts/stops the local `telegram-bot-api` server. Class-level singleton. |
| `src/widgets/GuiApplication.py` | `Application`: loads both screens, switches between them, wires quit hooks. |
| `src/widgets/StartUpWidget.py` | Screen 1 (`res/ui/startUp.ui`). |
| `src/widgets/ExplorerWidget.py` | Screen 2 (`res/ui/explorer.ui`) **and** `UploadWorker` (it is ~1300 lines). |
| `src/widgets/DownloadWorker.py` | `DownloadWorker` thread, name sanitising (`safeName`, `freePath`). |
| `src/widgets/UploadProgressDialog.py` | Modal progress dialog; also the base class of the download dialog. |
| `src/widgets/DownloadProgressDialog.py` | Subclass adding the "Clean temp files" button. |
| `src/widgets/utils.py` | `loadUiFile`, `toResPath`, `formatSize`, `formatTimestamp`, `describeError`. |
| `res/ui/*.ui` | Qt Designer forms. |
| `res/sql/schema.sql` | Idempotent schema (version 2). |

## Startup sequence

1. `python src` runs `__main__.main()`. `appInit()` calls `readOrCreateConfigFile()`.
2. `GuiApplication` is imported **inside** `main()` on purpose. Importing it imports `widgets/__init__.py`
   (which loads the config again) and `ExplorerWidget`, which has **class-level** `db = DatabaseManager()` and
   `tg = TelegramManager()`. So the database is opened (and created or migrated) at import time, after the
   "CosmicStorage starting" log line.
3. `Application()` loads `startUp.ui` and `explorer.ui`, creates both widget wrappers, sets the window icon and
   connects two `aboutToQuit` hooks (order matters, see below).
4. `runApp()` calls `StartUpWidget.show()`. If a bot token and chat id are saved, it emits
   `Signals.START_UP_SUCCESS` immediately and the screen is skipped, **unless** local mode is on and no
   API ID/Hash is saved (then it stays open so the user sees the warning).
5. `Application.signal(START_UP_SUCCESS)` calls `ExplorerWidget.show()`, which:
   * re-reads token/chat id (`tg.refreshIdentity()`),
   * starts the local Bot API server if `BotApiServer.isConfigured()` (re-raises `BotApiError` on failure),
   * sets the window title to the active mode,
   * polls `getMe` (`tg.getAuth()`) up to 100 times, 0.1 s apart, **on the GUI thread** (the window is frozen
     meanwhile) and raises `RuntimeError` if it never succeeds,
   * shows the explorer.
6. The explorer's **Start Up** button sends `Signals.GO_TO_START_UP`: the explorer closes, the local server is
   stopped (settings may change), and the start-up screen is shown with `skipIfSaved=False` (config re-read).

```mermaid
stateDiagram-v2
    [*] --> StartUp
    StartUp --> Explorer: START_UP_SUCCESS (saved or just entered credentials)
    Explorer --> StartUp: GO_TO_START_UP (Start Up button; disabled while busy)
    Explorer --> [*]: window closed
```

## Shutdown sequence

`Application.aboutToQuit` is connected in this order, and Qt runs slots in connection order:

1. `ExplorerWidget.backupDatabase` uploads `db.sqlite3` to the chat as a document (only if `connected` is true;
   `ExplorerWidget.close()` sets it false, so no backup is made while the start-up screen is shown).
2. `BotApiServer.stop`: terminates the child process (kills it after 5 s).

The backup must come first because in local mode it goes through the server. Extra safety nets: `BotApiServer.start()`
registers `atexit(stop)`, and on Windows the child is put into a job object with kill-on-close so it dies even if
CosmicStorage crashes.

## Threading model

| Thread | Owns | Notes |
|---|---|---|
| GUI thread | `ExplorerWidget.db`, `ExplorerWidget.tg`, all widgets and dialogs | Class-level singletons, shared by all explorer methods. |
| `QThreadPool` thread (one per transfer) | Its **own** `DatabaseManager()` and `TelegramManager()` | `UploadWorker` / `DownloadWorker` are `QRunnable`s. |

* **A sqlite3 connection must never cross threads.** Each worker creates its own `DatabaseManager`. The download
  worker even avoids a self-referencing closure in `_scan` so the connection is not garbage-collected on another
  thread.
* Workers talk to the GUI **only through Qt signals** (`WorkerSignals` / `DownloadSignals`). Progress sizes are
  declared `object`, not `int`, because Qt's `int` is 32-bit and files exceed 2 GB.
* **Cancel** is a `threading.Event` plus `TelegramManager.abort()`, which shuts down the socket of the request in
  flight so a worker blocked waiting for the Bot API server wakes up immediately.
* Only one transfer at a time: `ExplorerWidget.busy` is set when a transfer starts and cleared when the user closes
  its progress dialog. While busy, the toolbar buttons (`+`, Start Up, New folder, Download) and most menu actions are
  disabled and drops are ignored.

## Runtime files

| File / folder | Created by | Purpose |
|---|---|---|
| `config.ini` | `core/config.py` | Bot token, chat id, API ID/Hash, `LOCAL_MODE`, optional `[BOTAPI]`. **Contains secrets.** |
| `db.sqlite3` | `DatabaseManager` | The index. Back this up. |
| `db.sqlite3.v1.bak` | schema migration | Copy of a version-1 database taken before migrating. |
| `bin/telegram-bot-api[.exe]` | you, or `BotApiServer._download` | Local server binary (not shipped in the repo). |
| `botapi/` | `BotApiServer` | Server working dir: `server.log`, `tmp/`, per-bot cache and its own state (`td.binlog`...). |

All of these live in `dataDir()`: the working directory in development (so **run from the project root**), the folder
containing the executable in a PyInstaller build. Read-only assets (`res/`) come from `bundleDir()` (the working
directory in development, `sys._MEIPASS` when frozen). Always go through `resPath()` / `toResPath()`.

## Configuration modes

Local mode is active only when **both** hold (`BotApiServer.isConfigured()`):

* `[TELEGRAM] LOCAL_MODE` is not false (default **true**, written into `config.ini` when missing), and
* both `API_ID` and `API_HASH` are saved.

Otherwise the hosted API is used. The start-up checkbox *is* the `LOCAL_MODE` switch. `TelegramManager.isLocal`,
`maxPartSize` and `host` all derive from that one check at call time. Full reference: [LOCAL_BOT_API.md](LOCAL_BOT_API.md).

## Logging

`core.logger.getLogger("topic")` returns a child of the `cosmicstorage` logger. Topics in use: `app`, `config`, `db`,
`telegram`, `botapi`, `upload`, `download`, `explorer`, `ui`. Default level INFO; set `COSMICSTORAGE_LOG_LEVEL=DEBUG` for more.
The formatter replaces anything that looks like `bot<digits>:<token>` with `bot<redacted>`. In a windowed
PyInstaller build there is no console, so logging goes to a `NullHandler` (nothing is written to disk by the logger;
the local server writes its own `botapi/server.log`). Use `%`-style arguments, `log.exception()` inside `except`,
and never log config values or URLs built from the token.
