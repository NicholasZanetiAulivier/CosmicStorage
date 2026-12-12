# CosmicStorage

A desktop app (Python + PySide6) that uses **Telegram as cloud storage**. Files are split into parts,
sent to a Telegram chat through a bot, and indexed in a local SQLite database (`db.sqlite3`) that
forms a folder tree like Windows Explorer.

## Status

| Feature | State |
|---|---|
| Start-up screen (bot token, chat id, optional API ID/Hash) | done |
| File list with folder / file icons, regex search over names (type in the search box, press Enter) | done |
| Open a folder (double-click or Enter), go up (up button or Alt+Up, disabled in the root); the path box shows where you are and is editable: type a path (`/Photos/2024`, `Photos`, `..`) and press Enter to jump there | done |
| New folder in the current folder: toolbar button, **Ctrl+Shift+N** or right-click in the table | done |
| Rename a file or folder: select it, press **F2** or right-click -> Rename; edited in place (Enter saves, Esc cancels) | done |
| Move files and folders by dragging selected rows (Ctrl/Shift-click for several) onto a folder row. Files whose name clashes get ` (2)`, ` (3)`...; folders with the same name merge; a folder moved into itself or its own subfolders is skipped while the other items still move (a message lists what was not moved) | done |
| Upload via **+** button or drag & drop into the folder you are viewing, with progress dialog (names the destination folder) and Cancel | done |
| Large files: up to ~200 MB per part with the local Bot API server, 20 MB parts with the hosted API | done |
| Client-side encryption: every file part is encrypted (AES-256-GCM) before it leaves the computer | done |
| Encrypted database backup uploaded to the chat on quit | done |
| Export / Import of the database, `config.ini` and the encryption key | done |
| Cut / copy / paste (**Ctrl+X / C / V** or right-click), several items at once; folders merge, clashing files get ` (2)` | done |
| Delete (**Del** or right-click) with a confirmation listing what goes; the uploaded data stays in the Telegram chat | done |
| Download (double-click a file, right-click, or the toolbar arrow): several items, folders recursively, parts joined in order into a folder you choose; nothing on disk is overwritten | done |
| Uploading folders by drag & drop, with their subfolders (merges into existing folders) | done |
| A failed part of an upload or download is retried up to 5 times (waiting 2-30 s between tries) before the file is put on the failed list | done |
| Checksums: a SHA-256 of every file is stored at upload and verified after download; a mismatch is reported and nothing is saved | done |
| Busy window instead of a frozen UI: starting / stopping the local Bot API server, connecting to Telegram (with Cancel), search, move / copy / delete, export / import, and the work done on quit | done |

## Google Drive backup (optional)

The file list can be backed up to Google Drive and synced between computers, using your own Google OAuth client.
The backups are not encrypted. See [docs/GOOGLE_DRIVE.md](docs/GOOGLE_DRIVE.md).

## Roadmap / feature ideas

Not implemented yet. Roughly in order of value within each group; the items under *Safety* are the suggested
starting point.

### Safety and data integrity

1. **Real deletion and orphan cleanup.** Delete only removes the index entry; the messages stay in the chat. Use the Bot
   API's `deleteMessage` for an optional "delete from Telegram too", a trash with purge, and a cleanup of the parts left
   behind by cancelled or failed uploads.
2. **Automatic backups and a passphrase.** Export is manual. Periodic backups, and an optional passphrase protecting
   the exported file (it holds the encryption key), would make losing or leaking it less likely.

### Transfers

3. **Resume.** A cancelled or failed upload discards everything and a multi-GB file restarts from zero. Record the confirmed
   parts and continue from the next one.
4. **Queue and parallelism.** Transfers run one at a time in a modal dialog. A background queue with a small panel (several
   files at once, pause and resume) would keep the explorer usable.
5. **Duplicate detection.** Using the stored checksums, warn or skip when a file that is already stored is uploaded again.

### Explorer

6. **Search filters.** Search is a name regex only. Add filters for type, size and date, and saved searches.
7. **Preview and open.** Double-click always downloads. Preview images and text, or download to a temporary folder and open.
8. **Properties and storage view.** A properties dialog (total size, part count, upload date) and a usage summary by folder
    or type.
9. **Undo and trash.** Moves and deletes are immediate. A trash folder with restore would make mistakes recoverable.
10. **Export.** Export a folder's index as JSON, or a manifest, so the data can be rebuilt without the app.

### Smaller things

* Remember column widths, window size and the last sort order between runs.
* Drag files out of the explorer into the OS file manager to download them.

## Requirements

* Python 3.10+
* `pip install -r requirements.txt` (PySide6, requests, cryptography)
* A Telegram bot token from [@BotFather](https://t.me/BotFather) and the id of the chat the bot posts into
* Optional, for files over 20 MB parts: an API ID / API Hash from <https://my.telegram.org> and the
  `telegram-bot-api` server binary. See [docs/LOCAL_BOT_API.md](docs/LOCAL_BOT_API.md).

## Run

From the project root (the folder containing `src/` and `res/`):

```
python src
```

On first start enter the bot token and chat id (and optionally API ID/Hash). They are saved to
`config.ini` and the start-up screen is skipped on later runs; the **Start Up** button in the explorer
brings it back. For more terminal output set `COSMICSTORAGE_LOG_LEVEL=DEBUG`.

`config.ini` and `db.sqlite3` are created in the project root (in `%LocalAppData%\CosmicStorage` in an installed app).
**`db.sqlite3` is the only index of what is stored on Telegram. Keep it safe.** An encrypted copy is uploaded to
the chat whenever the app is closed normally.

## Encryption and backups

On the first start the app creates a random 256-bit key. It is stored apart from the app and its data, so updating or
uninstalling does not touch it: `%AppData%\CosmicStorageKeys\encryption.key` on Windows,
`~/.config/CosmicStorageKeys/` elsewhere. Every file part and the database backup sent to the chat are encrypted with
it, and file names are not sent.

**If the key is lost, the files cannot be recovered.** Press **Export** to save a `.csbackup` file with the database,
`config.ini` and the key, and **Import** (explorer or start-up screen) to restore it, for example on another computer.
That file is *not* encrypted and contains the bot token: keep it private. Export again after uploading more files.

Import also reads the `cosmicstorage-database.csdb` backup from the chat (download it with Telegram first). It holds
only the database, so the matching key must already be on the computer.

The encryption protects what is in Telegram. It does not protect the files from someone with access to your user
account. Anything uploaded by earlier versions is still unencrypted in the chat; delete those messages by hand.

## Modes

| | Local mode | Cloud mode |
|---|---|---|
| Needs | API ID/Hash, `telegram-bot-api` binary, bot logged out of the hosted API | bot token only |
| Part size | up to ~200 MB | 20 MB |
| Switch | **Local Bot API server** checkbox on the start-up screen (`[TELEGRAM] local_mode = true`) plus credentials | untick the checkbox (`local_mode = false`) |

`local_mode` defaults to `true`, so the start-up checkbox is ticked on a fresh install and asks for the API ID/Hash
(untick it to use cloud mode). The explorer's window title shows which mode is active. Details and `config.ini` reference: [docs/LOCAL_BOT_API.md](docs/LOCAL_BOT_API.md).

## Project layout

```
src/
  __main__.py              entry point; its docstring is the developer overview
  core/                    config.ini, logging, paths (dev vs PyInstaller), app signals
  services/
    DatabaseService.py     all SQL (tree of nodes + file parts, schema check)
    TelegramManager.py     Telegram Bot API client (sendDocument, getFile, ...)
    CryptoService.py       encryption key and encrypted format
    BackupService.py       export / import, encrypted database backup
    BotApiServer.py        runs the local telegram-bot-api server as a child process
  widgets/                 PySide6 screens: start-up, explorer, upload progress dialog
res/
  ui/*.ui                  screens designed in Qt Designer (widgets are looked up by objectName)
  sql/schema.sql           database schema (version 4)
  icon.png, icons/
docs/LOCAL_BOT_API.md      local server setup, building, config reference, test checklist
```

## Build an exe (Windows)

```
python -m pip install -r requirements.txt
python -m pip install pyinstaller
pyinstaller --noconsole --name CosmicStorage --paths src ^
  --add-data "res;res" ^
  --add-binary "bin/telegram-bot-api.exe;bin" ^
  src/__main__.py
```

Leave out `--add-binary` for a cloud-mode-only build. See
[docs/LOCAL_BOT_API.md](docs/LOCAL_BOT_API.md) for details.

## Database

SQLite, schema version 4: a `nodes` table (files and folders as an adjacency-list tree, root id 1, with a
SHA-256 for every file) and `file_parts` (Telegram `file_id` of every part).

**There are no migrations.** A database with a different schema (including those of earlier versions of
the app) is **erased** on start and an empty one is created, without a backup. The uploaded messages stay
in the chat, but the app no longer lists them.
