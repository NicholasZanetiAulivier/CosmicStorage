"""Client-side encryption: everything CosmicStorage sends to Telegram is encrypted on this computer first.

THE KEY
  32 random bytes, created the first time the app starts (when no key file exists yet) and stored as 64 hex
  characters in core.paths.keyDir()/encryption.key. That folder is outside both the install folder and the data
  folder, so updating or uninstalling the app keeps it. An existing key file is NEVER overwritten by a new one:
  a damaged one is reported, and importing a backup renames the previous key to encryption.key.<key id>.old.
  Without the key the data on Telegram cannot be read; the Export button saves a copy of it.

FORMAT of one encrypted piece (a file part, or the database backup)
  header  b"CSE1" | key id (8 bytes) | salt (16 random bytes)
  chunks  the plaintext in 1 MiB chunks, each AES-256-GCM (chunk + 16 byte tag)
  The AES key of a piece is HKDF-SHA256(key, salt), so a nonce is never reused under one key. The nonce is the
  chunk number plus a "last chunk" flag, so reordered, missing or truncated chunks fail to decrypt. The header
  is authenticated with every chunk. Chunking lets a 2 GB part be decrypted without holding it in memory.
"""
import hashlib
import io
import os
import secrets
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from core.logger import getLogger
from core.paths import keyDir

log = getLogger("crypto")

KEY_FILE = "encryption.key"
KEY_SIZE = 32
MAGIC = b"CSE1"
KEY_ID_SIZE = 8
SALT_SIZE = 16
HEADER_SIZE = len(MAGIC) + KEY_ID_SIZE + SALT_SIZE
CHUNK_SIZE = 1024 * 1024
TAG_SIZE = 16


class CryptoError(RuntimeError):
    """str(e) can be shown to the user."""


# ------------------------------------------------------------------ the key

def keyPath() -> Path:
    return keyDir() / KEY_FILE


def keyId(key: bytes) -> bytes:
    """Public fingerprint of a key, stored in every header so that a wrong key can be told from damaged data."""
    return hashlib.sha256(b"CosmicStorage key id" + key).digest()[:KEY_ID_SIZE]


def parseKey(text: str) -> bytes:
    """The contents of a key file -> the key."""
    try:
        key = bytes.fromhex(text.strip())
    except ValueError:
        key = b""
    if len(key) != KEY_SIZE:
        raise CryptoError("this is not a valid CosmicStorage encryption key")
    return key


def _writeKey(key: bytes):
    path = keyPath()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.unlink(missing_ok=True)
    #Written completely under another name first: a crash must not leave half a key behind
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(key.hex() + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


def loadOrCreateKey() -> bytes:
    """The encryption key; generated now if none has ever been made on this computer (for this user)."""
    path = keyPath()
    try:
        text = path.read_text(encoding="ascii", errors="replace")
    except FileNotFoundError:
        key = secrets.token_bytes(KEY_SIZE)
        _writeKey(key)
        log.info("Created a new encryption key in %s. Use Export to keep a copy of it somewhere safe.", path)
        return key
    try:
        return parseKey(text)
    except CryptoError as e:
        raise CryptoError(f"The key file {path} is damaged. Restore it from a backup; it was left as it is.") from e


def installKey(key: bytes):
    """Make `key` the current one (import). A different previous key file is kept next to it, never deleted."""
    path = keyPath()
    if path.exists():
        old = path.read_bytes()
        try:
            previous = parseKey(old.decode("ascii", "replace"))
        except CryptoError:
            previous = None
        if previous == key:
            return
        name = keyId(previous).hex() if previous else hashlib.sha256(old).hexdigest()[:16]
        os.replace(path, path.with_name(f"{KEY_FILE}.{name}.old"))
        log.info("The previous encryption key was kept next to the new one")
    _writeKey(key)


def addKey(key: bytes):
    """Remember another computer's key, for DEcrypting only. The current key stays the one used to encrypt."""
    if key == loadOrCreateKey():
        return
    path = keyPath().with_name(f"{KEY_FILE}.{keyId(key).hex()}.old")    #the same name installKey() uses
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(key.hex() + "\n")
        log.info("Added another encryption key next to the current one")


def otherKeys() -> list[bytes]:
    """Every readable key besides the current one (replaced by an import, or added by sync)."""
    keys = []
    for path in sorted(keyPath().parent.glob(f"{KEY_FILE}.*.old")):
        try:
            keys.append(parseKey(path.read_text(encoding="ascii", errors="replace")))
        except (CryptoError, OSError):
            log.warning("Ignored an unreadable old key file")
    return keys


# --------------------------------------------------------------- encryption

def _chunkCount(size: int) -> int:
    return max(1, -(-size // CHUNK_SIZE))       #an empty input still gets one (authenticated) chunk


def encryptedSize(size: int) -> int:
    """Bytes that `size` plaintext bytes occupy once encrypted."""
    return HEADER_SIZE + size + TAG_SIZE * _chunkCount(size)


def plainCapacity(limit: int) -> int:
    """Most plaintext bytes whose encrypted form still fits into `limit` bytes."""
    full, rest = divmod(limit - HEADER_SIZE, CHUNK_SIZE + TAG_SIZE)
    return full * CHUNK_SIZE + max(0, rest - TAG_SIZE)


def _cipher(key: bytes, salt: bytes) -> AESGCM:
    return AESGCM(HKDF(algorithm=SHA256(), length=32, salt=salt, info=b"CosmicStorage part v1").derive(key))


def _nonce(index: int, last: bool) -> bytes:
    return index.to_bytes(11, "big") + (b"\x01" if last else b"\x00")


def _readExactly(source, size: int) -> bytes:
    """`size` bytes of `source`, fewer only at its end."""
    data = source.read(size)
    while len(data) < size:
        more = source.read(size - len(data))
        if not more:
            break
        data += more
    return data


class EncryptingReader:
    """File-like object: read() returns the encrypted form of the next `size` bytes of `source`.

    The result is encryptedSize(size) bytes long, produced chunk by chunk while it is read.
    """

    def __init__(self, source, size: int, key: bytes):
        self._source = source
        self._left = size
        salt = secrets.token_bytes(SALT_SIZE)
        self._header = MAGIC + keyId(key) + salt
        self._cipher = _cipher(key, salt)
        self._buffer = memoryview(self._header)     #encrypted bytes not handed out yet
        self._index = 0
        self._chunks = _chunkCount(size)
        self._pending = encryptedSize(size)         #bytes still to be returned

    def _nextChunk(self) -> bytes:
        want = min(CHUNK_SIZE, self._left)
        data = _readExactly(self._source, want)
        if len(data) != want:                       #the file got shorter after its size was read
            raise RuntimeError("the file changed while it was being uploaded")
        self._left -= want
        encrypted = self._cipher.encrypt(_nonce(self._index, self._index == self._chunks - 1), data, self._header)
        self._index += 1
        return encrypted

    def read(self, n: int = -1) -> bytearray:
        n = self._pending if n is None or n < 0 else min(n, self._pending)
        out = bytearray(n)                          #allocated once: a part can be ~2 GB
        done = 0
        while done < n:
            if not self._buffer:
                self._buffer = memoryview(self._nextChunk())
            take = min(len(self._buffer), n - done)
            out[done:done + take] = self._buffer[:take]
            self._buffer = self._buffer[take:]
            done += take
        self._pending -= n
        return out


def decryptStream(source, destination, key: bytes, onProgress=None):
    """Decrypt one encrypted piece from the file object `source` and write the plaintext to `destination`.

    `onProgress(plaintextBytes)` runs after every chunk; raising from it stops the decryption.
    Raises CryptoError for a wrong key or damaged data. Chunks written before the damage was found are
    in `destination` by then, so the caller must discard it on any error.
    """
    header = _readExactly(source, HEADER_SIZE)
    if len(header) != HEADER_SIZE or not header.startswith(MAGIC):
        raise CryptoError("the data is not encrypted by CosmicStorage or is damaged")
    wanted = header[len(MAGIC):len(MAGIC) + KEY_ID_SIZE]
    if wanted != keyId(key):        #e.g. a file uploaded by another computer that shares this file list
        key = next((k for k in otherKeys() if keyId(k) == wanted), None)
        if key is None:
            raise CryptoError("it was encrypted with a different key (import the backup that has that key)")
    cipher = _cipher(key, header[-SALT_SIZE:])
    block = _readExactly(source, CHUNK_SIZE + TAG_SIZE)
    index = 0
    while True:
        following = _readExactly(source, CHUNK_SIZE + TAG_SIZE)
        try:
            data = cipher.decrypt(_nonce(index, not following), block, header)
        except (InvalidTag, ValueError):
            raise CryptoError("decryption failed: the data is damaged or was altered") from None
        destination.write(data)
        if onProgress is not None:
            onProgress(len(data))
        if not following:
            return
        block = following
        index += 1


def encryptBytes(data: bytes, key: bytes) -> bytes:
    return bytes(EncryptingReader(io.BytesIO(data), len(data), key).read())


def decryptBytes(data: bytes, key: bytes) -> bytes:
    out = io.BytesIO()
    decryptStream(io.BytesIO(data), out, key)
    return out.getvalue()
