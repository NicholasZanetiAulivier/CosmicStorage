"""Thin client for the Telegram Bot API (https://core.telegram.org/bots/api).

The bot token and chat id come from config.ini (core/config.py). Telegram is used purely as
cloud storage: every file part is a document sent to the configured chat, and Telegram's
returned `file_id` is what the database keeps for later download.

TWO MODES (chosen automatically, see services/BotApiServer.py)
  * LOCAL: API_ID/API_HASH are saved -> talks to the bundled `telegram-bot-api --local` server on
           127.0.0.1. Parts are 200 MB (LOCAL_PART_SIZE), downloads are unlimited and getFile returns a path on disk.
  * CLOUD: no API_ID/API_HASH, or [TELEGRAM] LOCAL_MODE = false -> https://api.telegram.org. Telegram allows uploads <= 50 MB
           but downloads only <= 20 MB, so parts are 20 MB (CLOUD_PART_SIZE) to stay downloadable.

Methods return the parsed JSON dict on success and None (sendDocument/getChat) on HTTP errors,
except sendMessage which raises. Network failures (no internet etc.) raise `requests` exceptions.

SECURITY: self.baseUrl contains the bot token. Never log it or any URL built from it.
"""
import io
import shutil
import socket
import threading
import time
from json import loads
from pathlib import Path

from http.client import HTTPConnection, HTTPSConnection
from urllib.parse import urlsplit, quote

from requests import get, post, Request

from core.config import optionalReadConfig
from core.logger import getLogger
from services.BotApiServer import BotApiServer

log = getLogger("telegram")

CLOUD_PART_SIZE = 20_000_000        #hosted Bot API: uploads could be 50 MB, but downloads are limited to 20 MB, so parts are 20 MB
LOCAL_PART_SIZE = 200_000_000       #local Bot API server: parts are 200 MB (the server itself would accept up to 2000 MB)
CLOUD_HOST = "https://api.telegram.org"
UPLOAD_INTERVAL = 1.0               #seconds: a bot may send about one message per second to a chat (https://core.telegram.org/bots/faq)

#Shared by every TelegramManager (each upload worker has its own instance, and the explorer has one for the
#backup on quit), so the limit holds for the whole process.
_uploadLock = threading.Lock()
_nextUpload = 0.0                   #time.monotonic() before which no upload may start


def _waitForUploadSlot():
    """Block until at least UPLOAD_INTERVAL seconds have passed since the previous upload started.

    Every sendDocument call, retries included, takes one slot. The slot is reserved under the lock and the
    sleep happens outside it, so concurrent callers are lined up one second apart instead of all waking at once.
    """
    global _nextUpload
    with _uploadLock:
        start = max(time.monotonic(), _nextUpload)
        _nextUpload = start + UPLOAD_INTERVAL
    delay = start - time.monotonic()
    if delay > 0:
        time.sleep(delay)


class _Slice:
    """Read-only view of at most `size` bytes of an open file, from its current position.

    Lets one part of a huge file be streamed without loading the whole file into memory.
    """

    def __init__(self, fp, size: int):
        self._fp = fp
        self._size = size
        self._left = size

    def read(self, n: int = -1) -> bytes:
        n = self._left if n is None or n < 0 else min(n, self._left)
        data = self._fp.read(n)
        self._left -= len(data)
        return data

    def __len__(self) -> int:
        return self._size

    def tell(self) -> int:      #the encoder computes length as len(obj) - tell()
        return 0


class TelegramManager:
    def __init__(self):
        self.refreshIdentity()
        self._conn = None       #connection of the sendDocument in flight (see abort)

    def refreshIdentity(self):
        """Re-read token/chat id from config (call after the user edited them on the start-up screen)."""
        self.botToken = optionalReadConfig("TELEGRAM", "BOT_TOKEN")
        self.chatId = optionalReadConfig("TELEGRAM", "CHAT_ID")

    @property
    def isLocal(self) -> bool:
        return BotApiServer.isConfigured()

    @property
    def host(self) -> str:
        return BotApiServer.url() if self.isLocal else CLOUD_HOST

    @property
    def baseUrl(self) -> str:
        return f"{self.host}/bot{self.botToken}"

    @property
    def maxPartSize(self) -> int:
        """Largest number of bytes that may go into one sendDocument call in the current mode."""
        return LOCAL_PART_SIZE if self.isLocal else CLOUD_PART_SIZE

    def getAuth(self):
        """True if the bot token is valid and Telegram is reachable (calls getMe)."""
        try:
            status = get(f"{self.baseUrl}/getMe", timeout=10).status_code
            if status == 200:
                return True
            log.warning("Telegram getMe returned HTTP %s (is the bot token correct?)", status)
            if self.isLocal and status in (401, 404):
                log.warning("In local mode the bot must first be logged out of the hosted API "
                            "(call /logOut once, then wait 10 minutes). See docs/LOCAL_BOT_API.md")
        except Exception as e:
            #Only the exception type: requests' messages can contain the URL, which contains the token.
            log.warning("Could not reach Telegram (%s)", type(e).__name__)
        return False

    def getChat(self):
        res = get(f"{self.baseUrl}/getChat?chat_id={self.chatId}")
        if(res.status_code == 200):
            return loads(res.text)
        log.warning("Telegram getChat returned HTTP %s", res.status_code)

    def sendDocument(self, file, filename: str = "document", onProgress=None):
        """Upload `file` to the chat, streaming it (nothing is read into memory beyond small blocks).

        `file` may be bytes, an open binary file, or a _Slice. Limits: see maxPartSize.
        Returns the response dict; the stored document is at result["result"]["document"]
        (file_id, file_unique_id, file_size) and the chat message id at result["result"]["message_id"].
        Returns None if Telegram answered with an error.

        Uploads are spaced at least UPLOAD_INTERVAL (1 s) apart, process-wide (see _waitForUploadSlot): this call
        waits for its turn right before sending, so it can take up to a second longer than the transfer itself.

        `onProgress(bytesJustSent)` is called after every chunk written to the socket (see _postWithProgress);
        raising from it aborts the upload and the exception propagates.
        """
        if isinstance(file, (bytes, bytearray)):
            file = io.BytesIO(file)
        #The multipart body is built by requests exactly as before (`files=`; it holds one part in memory),
        #but it is not handed to requests to send. _postWithProgress writes it to the socket in chunks.
        prepared = Request("POST", f"{self.baseUrl}/sendDocument", files={"document": file}, data={"chat_id": self.chatId}).prepare()
        _waitForUploadSlot()
        status, text = self._postWithProgress(prepared, onProgress)
        if status == 200:
            return loads(text)
        log.error("Telegram sendDocument failed: HTTP %s %s", status, text[:300])

    def abort(self):
        """Break the upload or download request running on another thread (it then raises). Thread-safe.

        Needed because in local mode the call spends most of its time waiting for the Bot API
        server's answer, where no progress callback can run.
        """
        conn = self._conn
        if conn is not None and conn.sock is not None:
            try:
                conn.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _postWithProgress(self, prepared, onProgress=None, chunkSize: int = 64 * 1024) -> tuple[int, str]:
        """Send an already prepared POST request (bytes body) and return (status, response text).

        NOTE on what "sent" means: onProgress counts bytes handed to the OS socket. With a remote host
        that tracks the real upload closely; with the local Bot API server (127.0.0.1) it only measures
        the copy to that server, which is nearly instant. The real upload to Telegram happens afterwards,
        while conn.getresponse() waits, and the server reports nothing about it.

        requests cannot report how much of a body has been sent, so the request line, the headers
        requests prepared (incl. Content-Length and the multipart boundary) and the body are written
        with http.client, `chunkSize` bytes at a time, calling onProgress(len(chunk)) after each one.
        """
        url = urlsplit(prepared.url)
        connect = HTTPSConnection if url.scheme == "https" else HTTPConnection
        conn = connect(url.hostname, url.port)          #no timeout: same as the old requests call
        self._conn = conn
        try:
            conn.putrequest("POST", url.path + (f"?{url.query}" if url.query else ""), skip_accept_encoding=True)
            for name, value in prepared.headers.items():
                conn.putheader(name, value)
            conn.endheaders()
            body = memoryview(prepared.body)
            for start in range(0, len(body), chunkSize):
                chunk = body[start:start + chunkSize]
                conn.send(chunk)
                if onProgress is not None:
                    onProgress(len(chunk))
            response = conn.getresponse()
            return response.status, response.read().decode("utf-8", "replace")
        finally:
            self._conn = None
            conn.close()

    def sendDocumentPart(self, fp, size: int, filename: str = "document", onProgress=None):
        """Upload the next `size` bytes of the open file `fp` as one document (see sendDocument).

        `onProgress(bytesJustSent)` runs on the calling thread while the part is sent.
        """
        return self.sendDocument(_Slice(fp, size), filename, onProgress)

    def sendMessage(self, message):
        body = {
            "chat_id": self.chatId,
            "text": message
        }
        res = post(f"{self.baseUrl}/sendMessage", json=body)
        if res.status_code == 200:
            return loads(res.text)
        raise RuntimeError(res.text)

    def _openGet(self, url: str):
        """Start a GET and return (connection, response). abort() breaks it while it waits or reads.

        No timeout in local mode: getFile only answers once the local server has fetched the whole part (up to
        200 MB) from Telegram. Errors from http.client do not contain the URL, so they are safe to log.
        """
        u = urlsplit(url)
        connect = HTTPSConnection if u.scheme == "https" else HTTPConnection
        conn = connect(u.hostname, u.port, timeout=None if u.scheme == "http" else 60)
        self._conn = conn
        conn.request("GET", u.path + (f"?{u.query}" if u.query else ""))
        return conn, conn.getresponse()

    def getDocument(self, file_id):
        """Resolve a stored file_id to Telegram's file_path.

        Cloud mode: a relative path, bytes live at https://api.telegram.org/file/bot<token>/<file_path>.
        Local mode: an absolute path on this computer (inside the Bot API server's folder).
        """
        try:
            conn, res = self._openGet(f"{self.baseUrl}/getFile?file_id={quote(file_id)}")
            text = res.read().decode("utf-8", "replace")
            conn.close()
        finally:
            self._conn = None
        if res.status != 200:
            raise RuntimeError(f"getFile failed: HTTP {res.status} {text[:300]}")
        return loads(text)["result"]["file_path"]

    def downloadPart(self, file_id, destination, onProgress=None) -> int:
        """APPEND one stored part to the file `destination`. Returns the number of bytes added.

        Local mode takes the file out of the server's cache (moved if `destination` is still empty or missing,
        so a one-part file is not copied; otherwise copied, then removed from the cache). Cloud mode streams it
        over HTTPS (Telegram refuses parts > 20 MB there).
        `onProgress(bytesJustWritten)` runs on the calling thread; raising from it stops the download.
        """
        filePath = self.getDocument(file_id)
        destination = Path(destination)
        before = destination.stat().st_size if destination.exists() else 0
        written = 0

        def copy(source):
            nonlocal written
            with open(destination, "ab") as out:
                while block := source.read(1024 * 1024):
                    out.write(block)
                    written += len(block)
                    if onProgress is not None:
                        onProgress(len(block))

        if self.isLocal:
            cached = Path(filePath)
            if before == 0:
                shutil.move(cached, destination)
                written = destination.stat().st_size
                if onProgress is not None:
                    onProgress(written)
            else:
                with open(cached, "rb") as source:
                    copy(source)
                cached.unlink(missing_ok=True)
            return written
        try:
            conn, res = self._openGet(f"{CLOUD_HOST}/file/bot{self.botToken}/{quote(filePath)}")
            if res.status != 200:
                raise RuntimeError(f"Downloading the part failed: HTTP {res.status}")
            copy(res)
            conn.close()
        finally:
            self._conn = None
        return written
