# Local Telegram Bot API (2 GB files)

PyStore can run the official [`telegram-bot-api`](https://github.com/tdlib/telegram-bot-api) server
as a hidden child process (`--local` mode). Limits go from 50 MB upload / 20 MB download to
**2000 MB upload / unlimited download**. Parts are streamed from disk (no RAM use) and downloads
are moved from the server's folder instead of being sent over HTTP.

If no API ID/Hash is saved, PyStore keeps using the hosted API (old behaviour, 50 MB parts).

## What the developer must do once

1. **Get `telegram-bot-api.exe`.** The official project publishes no binaries and it cannot be
   installed with pip, so it must be built once. No local toolchain is needed:
   GitHub -> *Actions* -> **Build telegram-bot-api (Windows)** -> *Run workflow*, then download the
   `telegram-bot-api-windows-x64` artifact. (Alternatives: build it yourself per the upstream README,
   or point `[BOTAPI] DOWNLOAD_URL` in config.ini at a zip/exe you host or trust.)
2. Put it at `bin/telegram-bot-api.exe` in the project root.
3. `pip install -r requirements.txt`  (new dependency: `requests-toolbelt`).

## Building the PyInstaller exe

```
pyinstaller --noconsole --name PyStore --paths src ^
  --add-data "res;res" ^
  --add-binary "bin/telegram-bot-api.exe;bin" ^
  src/__main__.py
```
(add `--onefile` if you use it). The server is found in `<bundle>/bin/` automatically. config.ini,
db.sqlite3 and the server's `botapi/` working folder live next to the exe (config.ini used to be in the
temp folder; it was moved so settings survive restarts). Antivirus tools sometimes flag bundled
server binaries; this is a false positive, but you may need an exclusion.

## What each user must do once

1. Get **API ID / API Hash** at <https://my.telegram.org> -> *API development tools*, and enter them on
   the start-up screen.
2. **Log the bot out of the hosted API** (required by Telegram before a bot can use a local server).
   Open this in a browser once, with your token:
   `https://api.telegram.org/bot<TOKEN>/logOut`
   then wait ~10 minutes. Afterwards the bot works only through local servers
   (to go back to the hosted API, clear API ID/Hash, and call `/close` on the local server first).
   Stored `file_id`s keep working.

## config.ini reference

```
[TELEGRAM]
bot_token = ...
chat_id = ...
api_id = 123456
api_hash = abcdef...

[BOTAPI]            ; all optional
exe_path = C:\tools\telegram-bot-api.exe
download_url = https://example.com/telegram-bot-api.zip
port = 8081         ; default: a random free port on 127.0.0.1
```

Server log: `botapi/server.log`. Terminal logging topic: `botapi` (`PYSTORE_LOG_LEVEL=DEBUG` for more).

## Quick manual test (nothing was run in development)

1. Enter token, chat id, API ID/Hash, press Start. Log should show "Local Bot API server is ready"
   then "Telegram bot connected". If `getMe` fails with 401/404, the `/logOut` step is missing or the
   10 minutes have not passed.
2. Upload a 300 MB file: log should say "1 part(s)". A 3 GB file should be 2 parts.
3. Closing the app must also close `telegram-bot-api.exe` (check Task Manager).
4. `TelegramManager().downloadFile(file_id, "out.bin")` downloads a part (UI download is not wired yet).

## Known caveats

* Untested here: the code was written without running it. The CI recipe follows upstream's vcpkg build
  instructions but may need tweaks on first run.
* `FilePart` sizes of old (50 MB) uploads are unaffected; new uploads just use bigger parts.
* Quitting while an upload runs cancels it (same as before).
