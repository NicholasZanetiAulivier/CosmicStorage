# Local Telegram Bot API (200 MB parts)

CosmicStorage can run the official [`telegram-bot-api`](https://github.com/tdlib/telegram-bot-api) server
as a hidden child process (`--local` mode). Limits go from 50 MB upload / 20 MB download to
**2000 MB upload / unlimited download**. CosmicStorage splits files into **200 MB parts** in this mode. Parts are streamed from disk (no RAM use) and downloads
are moved from the server's folder instead of being sent over HTTP.

If no API ID/Hash is saved, CosmicStorage uses the hosted API instead. Uploads are then split into **20 MB
parts** (Telegram would accept 50 MB uploads, but hosted downloads are capped at 20 MB, so bigger parts
could not be fetched back).

> **Note:** `[TELEGRAM] LOCAL_MODE` is the master switch and defaults to `true`. The start-up screen's
> **Local Bot API server** checkbox shows and edits it: ticked = local mode (API ID/Hash required), unticked =
> cloud mode (saved credentials are kept). If local mode is on but no credentials are saved, the start-up
> screen is not skipped and the status line asks for them. The explorer's window title shows the active mode.

## What the developer must do once

1. **Get `telegram-bot-api` (`telegram-bot-api.exe` on Windows).** The official project publishes no
   binaries and it cannot be installed with pip, so build it once following the
   [upstream instructions](https://github.com/tdlib/telegram-bot-api#installation), or point
   `[BOTAPI] DOWNLOAD_URL` in config.ini at a zip/exe you host or trust (it is downloaded once into `bin/`).
   This repository does not include a build workflow or a binary.
2. Put it at `bin/telegram-bot-api.exe` in the project root (or leave it on your `PATH`, or set
   `[BOTAPI] EXE_PATH`). CosmicStorage looks in this order: `EXE_PATH`, `<bundle>/bin/`, `<project or exe folder>/bin/`,
   `PATH`, then `DOWNLOAD_URL`.
3. `pip install -r requirements.txt` (PySide6 and requests; Python 3.10+).

## Building the PyInstaller exe

```
pyinstaller --noconsole --name CosmicStorage --paths src ^
  --add-data "res;res" ^
  --add-binary "bin/telegram-bot-api.exe;bin" ^
  src/__main__.py
```
(add `--onefile` if you use it; on Linux/macOS use `:` instead of `;` in `--add-data`/`--add-binary`).
The server is found in `<bundle>/bin/` automatically. config.ini, db.sqlite3 and the server's `botapi/`
working folder live next to the exe, so settings and the file index survive restarts. Antivirus tools sometimes flag bundled
server binaries; this is a false positive, but you may need an exclusion.

## What each user must do once

1. Get **API ID / API Hash** at <https://my.telegram.org> -> *API development tools*, and enter them on
   the start-up screen.
2. **Log the bot out of the hosted API** (required by Telegram before a bot can use a local server).
   Open this in a browser once, with your token:
   `https://api.telegram.org/bot<TOKEN>/logOut`
   then wait ~10 minutes. Afterwards the bot works only through local servers
   (to go back to the hosted API, clear API ID/Hash, and call `/close` on the local server first).
   Stored `file_id`s keep working. The start-up screen has a *How to* button with these steps.

## config.ini reference

```
[TELEGRAM]
bot_token = ...
chat_id = ...
api_id = 123456
api_hash = abcdef...     ; 32 hex characters
local_mode = true        ; false = cloud mode (credentials stay saved); written as true when missing; set by the start-up checkbox

[BOTAPI]            ; all optional
exe_path = C:\tools\telegram-bot-api.exe
download_url = https://example.com/telegram-bot-api.zip
port = 8081         ; default: a random free port on 127.0.0.1 (the server only binds 127.0.0.1)
```

Server log: `botapi/server.log`. Terminal logging topic: `botapi` (`COSMICSTORAGE_LOG_LEVEL=DEBUG` for more).

## Manual test checklist (1-3 verified)

These checks were run by the maintainer and pass. Repeat them after changing the upload or server code.

1. Enter token, chat id, API ID/Hash, press Start. Log shows "Local Bot API server is ready"
   then "Telegram bot connected". If `getMe` fails with 401/404, the `/logOut` step is missing or the
   10 minutes have not passed.
2. Upload a 150 MB file: log says "1 part(s)". A 500 MB file is 3 parts. While a part is in flight the progress
   bar is a busy indicator with an elapsed timer; it only advances when Telegram confirms a part.
3. Closing the app also closes `telegram-bot-api.exe` (check Task Manager). On quit a copy of `db.sqlite3` is
   uploaded to the chat as a backup.
4. (Not yet verified) Double-click an uploaded file, pick a folder and compare the result with the original. Repeat
   with a file over 200 MB (so it is split into several parts), and download the same file twice (the first download takes it out of the server's cache).

## Cleaning temporary files

When a download ends (completed, cancelled or with errors) and local mode is on, the download dialog shows a
**Clean temp files** button. It deletes what the local server cached under `botapi/` (`tmp/` and the per-bot
`documents/`, `photos/`, ... folders) and reports how much space was freed. Finished parts are moved out of that
cache, so what remains is mostly the debris of cancelled/failed downloads. The server's own state (database,
binlog) is never touched.

## Cleanup on quit (built app)

In a built (PyInstaller) app, quitting stops the server and then deletes the whole `botapi/` folder in the app data
folder: cache, temp files, `server.log` and the server's own state (database, binlog). The next Start recreates it and
logs the bot in again, which takes a moment longer. Running from source (`python src`) never does this. If a file is
still locked (Windows), the delete is retried for a few seconds, and the folder is left in place if it still fails.

## Known limitations

* A file with parts over 20 MB can only be downloaded in local mode.
* Cancelling an upload writes nothing to the database; parts already sent stay on Telegram as unreferenced
  messages.
* `FilePart` sizes of old (cloud) uploads are unaffected; new local-mode uploads just use bigger parts.
* Antivirus tools sometimes flag bundled server binaries (false positive); an exclusion may be needed.
