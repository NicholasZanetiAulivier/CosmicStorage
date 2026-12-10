# CosmicStorage developer documentation

> **AI-generated documentation.** The files in this folder (except `LOCAL_BOT_API.md`, see below) were written by
> **Claude, an AI assistant made by Anthropic**, on 2026-12-10, by reading the source code in this repository.
> They have not been reviewed line by line by a human and nothing was executed or tested to produce them
> (the app needs a real Telegram bot, so behaviour was inferred from the code and its docstrings).
> **The source code is the final authority.** If a document and the code disagree, trust the code and please fix the document.

CosmicStorage is a desktop app (Python 3.10+, PySide6) that uses a **Telegram chat as cloud storage**. Files are split into
parts, each part is sent to the chat with a bot, and a local SQLite file (`db.sqlite3`) remembers which Telegram
messages make up which file, arranged as a folder tree like Windows Explorer.

## Which document do I read?

| I want to... | Read |
|---|---|
| Understand how the pieces fit, startup/shutdown, threads, runtime files | [ARCHITECTURE.md](ARCHITECTURE.md) |
| Change anything about the data model, SQL, migrations, move/copy/delete rules | [DATABASE.md](DATABASE.md) |
| Understand uploads, downloads, part sizes, local vs cloud mode, the Telegram client | [TRANSFERS_AND_TELEGRAM.md](TRANSFERS_AND_TELEGRAM.md) |
| Change the screens, shortcuts, drag & drop, progress dialogs, `.ui` files | [UI_GUIDE.md](UI_GUIDE.md) |
| Set up a dev environment, follow conventions, add features, avoid known traps | [DEVELOPMENT.md](DEVELOPMENT.md) |
| Set up or debug the local `telegram-bot-api` server (200 MB parts) | [LOCAL_BOT_API.md](LOCAL_BOT_API.md) *(pre-existing, written by the maintainer, not AI-generated)* |

The project [README](../README.md) has the user-facing feature list, roadmap and build command. Every source file
also starts with a long docstring; those are accurate and worth reading next to these documents.

## The 60-second mental model

1. **Everything is a node.** A file or a folder is one row in the `nodes` table. A folder is a node with
   `is_directory = 1`; every node points at its parent. Node id `1` is the root (`/`).
2. **A file is a list of parts.** `file_parts` holds, per file, the ordered Telegram `file_id`s of the messages
   that contain its bytes. The file's size is the sum of its parts (kept in sync by SQL triggers).
3. **`db.sqlite3` is the only index.** Telegram has no folder structure. Lose the database and you lose the
   file list (the data stays in the chat but nothing says which parts belong together). The app uploads a copy of
   the database to the chat when it is closed normally.
4. **Two modes.** *Local mode* runs the official `telegram-bot-api` server as a hidden child process and allows
   parts of ~200 MB. *Cloud mode* talks to `api.telegram.org` and must use 20 MB parts.
5. **Uploads are all-or-nothing for the index.** Parts are uploaded first; the database is written only after
   every file of the batch is on Telegram, in one transaction. Cancel leaves the database untouched.
6. **Deleting only deletes the index entry.** The messages stay in the Telegram chat.
7. **Copy is free.** A copied file's `file_parts` rows point at the *same* Telegram messages as the original.

## Glossary

| Term | Meaning |
|---|---|
| **node** | A row of `nodes`: a file or a folder. |
| **part** | One chunk of a file stored as one Telegram document (message). `FilePart` in code. |
| **index** | The SQLite database. |
| **local mode** | `telegram-bot-api --local` child process on `127.0.0.1`; ~200 MB parts, unlimited download. |
| **cloud mode** | Hosted `https://api.telegram.org`; 20 MB parts. |
| **busy** | Explorer state from the moment an upload/download starts until its dialog is closed. |
| **dataDir / bundleDir** | Where runtime files are written / where read-only `res/` lives (differs in PyInstaller builds). |
| **orphan** | A Telegram message no database row refers to (from cancelled/failed uploads or deletes). |
