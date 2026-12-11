# Uploads, downloads and the Telegram client

> **AI-generated documentation.** Written by Claude (Anthropic's AI assistant) on 2026-12-10 from reading the
> source code; not reviewed line by line by a human and not verified by running the app. The code is the final
> authority. See [README.md](README.md) for the full notice.

## Local mode vs cloud mode

| | Local mode | Cloud mode |
|---|---|---|
| Endpoint | `http://127.0.0.1:<port>` (child process) | `https://api.telegram.org` |
| Part size (`TelegramManager.maxPartSize`) | `LOCAL_PART_SIZE` = 200,000,000 bytes | `CLOUD_PART_SIZE` = 20,000,000 bytes |
| Why that size | Chosen part size; the server upload limit is 2000 MB, so there is plenty of headroom | Hosted API accepts 50 MB uploads but only **20 MB downloads**, so bigger parts could not be fetched back |
| `getFile` returns | An **absolute path on this computer** (the server's cache) | A relative path, bytes served from `/file/bot<token>/<path>` |
| Download of a part | Moved (or copied) out of the server's cache | Streamed over HTTPS |
| Needs | API ID/Hash, server binary, bot logged out of the hosted API | Bot token only |

The mode is decided by `BotApiServer.isConfigured()` (see [ARCHITECTURE.md](ARCHITECTURE.md#configuration-modes)) every time
it is asked, so `TelegramManager.isLocal` is not cached. Server setup, building and the manual test checklist are in
[LOCAL_BOT_API.md](LOCAL_BOT_API.md).

## Encryption

`services/CryptoService.py` (its docstring describes the byte format). Each part is a separate container: a header
with the key id and a random salt, then 1 MiB AES-256-GCM chunks under a key derived from the master key and the salt.
A part therefore takes `encryptedSize(n)` bytes on Telegram, and holds at most `plainCapacity(maxPartSize)` bytes of the
file. `file_parts.size_bytes` and the SHA-256 refer to the unencrypted content.

On download each part goes to `<random>.enc` in the target folder, is decrypted onto `<random>.part`, and removed. A
download therefore briefly needs disk space for one extra part. A wrong key and altered data are reported separately.

## Upload flow

Triggered by the `+` button (file dialog, files only), drag & drop of files **or folders** from the OS, or the
context menu. Entry point: `ExplorerWidget.onFilesUpload(paths)`.

```mermaid
sequenceDiagram
    participant UI as ExplorerWidget (GUI thread)
    participant D as UploadProgressDialog
    participant W as UploadWorker (pool thread)
    participant T as Telegram (via TelegramManager)
    participant DB as db.sqlite3
    UI->>UI: ignore if busy; set busy
    UI->>D: begin(worker, count, destination)
    UI->>W: threadPool.start(worker)
    W->>W: _scan: walk dropped folders
    loop each file
        loop each part (<= maxPartSize)
            W->>T: sendDocumentPart (streamed from disk)
            T-->>W: file_id, file_unique_id, message_id
        end
        W-->>D: fileStarted / fileProgress / fileDone
    end
    W-->>D: committing
    W->>DB: addTree(...) in ONE transaction
    W-->>D: finished(UploadResult)
    D-->>UI: uploadFinished, then closed
    UI->>UI: loadFileList(); busy = false on close
```

Key points:

* **Scan.** `_scan` turns the dropped paths into `(folders, files, unreadable)`. Folders are *key tuples* from the
  destination, e.g. `((0, "Photos"), "2024")`. The leading index (`0`) keeps two dropped folders with the same name
  apart. Symlinks to folders are not followed (`os.walk` plus an explicit skip). Folders that cannot be listed
  become failures.
* **Per file** (`_uploadOne`): `partCount = ceil(size / maxPartSize)`; each part is a `_Slice` view of the open file,
  so memory use stays small. Telegram's reply provides `file_id`, `file_unique_id` and `message_id`, saved in a
  `FilePart`. A `None` reply (HTTP error) raises `RuntimeError("Telegram rejected part ...")`.
  Empty (0-byte) files get zero parts and are registered anyway with a warning.
* **Part retries.** Each part is sent through `retryPart` (`widgets/utils.py`): if the send raises or Telegram
  answers with an error, the part is sent again, up to `PART_RETRIES` (5) times, waiting 2, 4, 8, 16 and 30 s
  between attempts (see "Retrying a part" below). Only when the retries are used up does the file fail, so one bad
  part out of 100 no longer throws the others away.
* **Checksum.** `_HashingReader` feeds a SHA-256 with the bytes as they are read into the request, so the file is not
  read twice. If fewer bytes could be read than the file had at the start, it fails with
  `"the file changed while it was being uploaded"`.
* **Commit is atomic and last.** After every file is on Telegram, `DatabaseManager.addTree()` writes all folders and
  files in one transaction. If the database write fails, all pending files are reported as failed.
* **Cancel** (`UploadWorker.cancel()`): sets an event and aborts the in-flight request. Nothing is written to the
  database, **even files that were fully uploaded** (`UploadResult.discarded`). Their messages stay in the chat as orphans.
* **A failed file** does not stop the batch: it is logged, listed in `UploadResult.failures` and the next file is tried.
  Failed files are not written to the database either way.
* **Retry** (`UploadWorker(retry=failures)`): a new worker for only the failed items. Each keeps its folder key so a
  file of an uploaded folder goes back into that folder; folders that already exist are merged into.
* `finished` is **always emitted exactly once**, even after a crash (the `finally` in `run()`).

### Honest progress (why the bar looks odd in local mode)

With the local server, bytes reach `127.0.0.1` almost instantly; the real upload to Telegram happens while the HTTP
call waits for the answer, and the server reports nothing about it. So in local mode:

* `onBytes` ignores byte counts; the worker emits `fileWaiting(confirmedBytes, total, part, partCount)` before each part;
* the dialog switches the bar to a busy indicator with an elapsed-time label and only advances when Telegram
  **confirms** a part.

In cloud mode, bytes written to the socket are real progress and are reported (throttled to every 0.05 s).
The file bar runs 0..1000 (`FILE_BAR_STEPS`) because a byte count would overflow a 32-bit int for large files.

## Download flow

Triggered by double-click or Enter on a file, the toolbar arrow, or the context menu (multi-selection allowed;
double-clicking a folder opens it, it does not download). `ExplorerWidget.download(ids)` asks for a destination folder
(remembered for next time, default: the OS Downloads folder), then starts a `DownloadWorker`.

1. **Scan** (`DownloadWorker._scan`): `topLevelNodes` removes redundant selections; local folders are created
   immediately (empty ones too; downloading the root puts its contents straight into the destination). An existing
   **folder** of the same name is merged into; an existing **file** in the way makes the folder `name (2)`.
2. **Per file** (`_downloadOne`):
   * Validate the index: part orders must be exactly `1..n` and sizes must sum to the file size, else
     `"the database is missing parts of this file"`.
   * In cloud mode, refuse files with any part over 20 MB (`"switch on local mode to download it"`).
   * Create `<random>.part` in the target folder, append each part in order via `TelegramManager.downloadPart`, check
     each returned byte count equals the stored part size. A part that fails (network or Telegram error, incomplete
     data) is fetched again up to `PART_RETRIES` times (see "Retrying a part" below); a wrong key (`CryptoError`)
     is not retried.
   * Read the joined file back and compare its SHA-256 with `nodes.sha256` (the dialog shows "Verifying checksum").
     A difference fails the file with `"checksum mismatch: the downloaded data is corrupted"`.
   * Only then rename to the final name (`freePath` adds ` (2)`...; **nothing on disk is overwritten**). The temp file
     is deleted in a `finally`, so failures and cancels leave no half files. Completed files are kept on cancel.
3. **Names on disk**: `safeName` replaces `/` and NUL, and on Windows also `<>:"\|?*`, control characters, trailing
   dots/spaces, and prefixes reserved device names (`CON`, `NUL`, `COM1`...) with `_`.
4. **Retry** works like upload retry (`DownloadWorker(retry=...)`); items deleted from the index meanwhile fail with
   `"no longer in the index"`.
5. **Clean temp files** (local mode only; button in the download dialog): `BotApiServer.cleanTempFiles()` deletes the
   server's cached downloads under `botapi/<bot>/documents|photos|...` and `botapi/tmp`, never its database or binlog.
   Parts of finished downloads are *moved* out of the cache, so what remains is mostly the debris of failed or cancelled runs.

### Retrying a part

`retryPart(action, what, log, cancel, cancelledError, retries=PART_RETRIES, giveUpOn=())` in `widgets/utils.py` is
used by both `UploadWorker._uploadOne` and `DownloadWorker._downloadOne`, one call per part.

* Up to **5 retries** (6 attempts) with a growing pause: 2, 4, 8, 16, 30 s (about a minute in total). Every retry is
  logged as a warning (`<file>: part n/m failed (<reason>); retry k/5 in s s`). The reason goes through
  `describeError`, which masks the bot token. After the last retry the original exception propagates and the file
  fails as before (it lands on the failed list and can be retried by hand).
* **Cancel is respected.** An exception while `cancel` is set is never retried, and the pause between attempts is
  a `cancel.wait()`, so cancelling does not have to wait it out.
* **The action must be safe to repeat.** Upload: `_HashingReader.mark()` is called at the start of each part and
  `rewind()` seeks the file back and restores the SHA-256 state, so a retried part is read and hashed again from its
  start and the file's checksum stays right. Download: `downloadPart` appends, so each attempt first deletes the
  `.enc` file and truncates the `.part` file back to the bytes of the parts that are already done.
* Not retried: `CryptoError` while decrypting (a wrong key is not a transient fault), and anything that fails
  outside a part, such as the database write.
* A permanent error (for example a wrong bot token) is also retried, so it costs about a minute before the file
  is reported as failed.
* An upload that failed *after* Telegram had stored the document (the reply got lost) leaves that first message
  in the chat as an orphan, the same as any other failed upload (see Known gaps).

> **Integrity limits.** The checksum detects a difference between what was uploaded and what was saved. It cannot
> repair it, and it only covers files when they are downloaded.

## `TelegramManager`

A thin client written with `requests` for simple calls and raw `http.client` for streaming calls.

| Method | What it does | On failure |
|---|---|---|
| `getAuth()` | `GET getMe`, 10 s timeout. Logs a hint about `/logOut` on 401/404 in local mode. | returns `False` |
| `getChat()` | `GET getChat` | returns `None` on HTTP error |
| `sendDocument(file, filename, onProgress)` | Builds the multipart body with `requests`, then **writes it to the socket itself** in 64 KB chunks calling `onProgress(n)` (`_postWithProgress`). | returns `None` on non-200 |
| `sendDocumentPart(fp, size, ...)` | `sendDocument(_Slice(fp, size), ...)`: sends the next `size` bytes of an open file. | same |
| `sendMessage(text)` | `POST sendMessage` | **raises** `RuntimeError` |
| `getDocument(file_id)` | `getFile`, returns `file_path` | raises `RuntimeError` |
| `downloadPart(file_id, dest, onProgress)` | **Appends** one part to `dest`, returns bytes added | raises |
| `abort()` | Shuts down the socket of the request in flight (thread-safe) | n/a |

Details that are easy to trip over:

* `requests` cannot report how much of a body was sent, hence the manual `http.client` write loop. There is **no
  timeout** on the upload connection and none for local-mode GETs, because `getFile` only answers once the server has
  fetched the whole part (up to 200 MB).
* `onProgress` may raise (that is how cancel stops an upload mid-stream); the exception propagates. `UploadCancelled`
  deliberately does not subclass `OSError` so lower layers do not wrap it.
* `_Slice` exposes `read`, `__len__` and a `tell()` that returns 0 because the multipart encoder computes the length as
  `len(obj) - tell()`.
* `downloadPart` in local mode **moves** the cached file when the destination is empty (so a one-part file is not
  copied), otherwise copies it and unlinks the cache file. The first download of a part consumes it from the cache; downloading the same
  file again makes the server fetch it from Telegram again.
* **Rate limit.** Telegram soft-limits a bot to about one message per second per chat, so `sendDocument` calls
  `_waitForUploadSlot()` right before sending: an upload starts at least `UPLOAD_INTERVAL` (1 s) after the previous
  one started. The state is module-level, so it is shared by all `TelegramManager` instances (upload workers, the
  explorer's backup on quit). Every attempt counts, retries included. A part that takes longer than a second to
  send is never delayed; only short uploads (small files, the database backup) wait.
* One `TelegramManager` instance holds one in-flight connection (`self._conn`); that is why each worker has its own.

### Database backup

`ExplorerWidget.backupDatabase()` takes a snapshot with SQLite's backup API, encrypts it and sends it as
`cosmicstorage-database.csdb` on normal quit. The chat accumulates these. The Import button reads them (database only,
same key needed). `services/BackupService.py` also does Export / Import of database, `config.ini` and key.

## Security notes

* The bot token is part of every Bot API URL. `TelegramManager.baseUrl` contains it: never log it or any URL built from it.
  `logger.py` masks token-looking strings and `describeError()` masks the configured token, but do not rely on that.
  Log exception **types**, as the existing code does.
* `config.ini` stores token, chat id and API hash **in plain text**.
* Parts and database backups are encrypted. The key file and exported backups are plain: protect them.
* The local server binds `127.0.0.1` only; `api_hash` is passed through environment variables, not the command line.
* Telegram requires a bot to be logged out of the hosted API (`/logOut`, then ~10 minutes) before it can use a local server;
  see [LOCAL_BOT_API.md](LOCAL_BOT_API.md).

## Known gaps (also in the README roadmap)

* Cancelled/failed uploads and deletes leave orphaned messages in the chat; no cleanup exists.
* No resume: an interrupted multi-GB upload restarts from zero (a single failed part is retried, see above, but
  once the retries are used up the file starts over on a manual retry).
* One transfer at a time, in a modal dialog.
* No duplicate detection.
