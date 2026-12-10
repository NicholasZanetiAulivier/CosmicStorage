"""Terminal logging for CosmicStorage.

Usage in any module:

    from core.logger import getLogger
    log = getLogger("upload")            # short, topic-style name: app, config, db, telegram, upload, ui, ...
    log.info("Uploading %s", name)       # use %-style args, not f-strings, so formatting is lazy

Levels: INFO = important user-visible actions (startup, uploads, database erase/creation, backups),
        DEBUG = chatty details (listing a folder, opening a DB connection),
        WARNING/ERROR = something was skipped or failed (use log.exception(...) inside except
        blocks to include the traceback).
The default level is INFO; set the environment variable COSMICSTORAGE_LOG_LEVEL=DEBUG for more.

Safety: Telegram bot tokens are part of every Bot API URL
(https://api.telegram.org/bot<TOKEN>/...), and `requests` exceptions often include that URL.
The formatter below therefore masks anything that looks like a bot token in every line it
prints. Still, never log config values or URLs on purpose.

This module has no Qt/PySide imports and no project imports, so every other module may use it.
Logging is thread-safe, so the upload worker thread and the GUI thread can both log.
"""
import logging
import os
import re
import sys

ROOT_NAME = "cosmicstorage"
_configured = False
_TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")


class _Formatter(logging.Formatter):
    """'HH:MM:SS LEVEL   topic: message', with bot tokens masked (also inside tracebacks)."""

    def format(self, record: logging.LogRecord) -> str:
        record.topic = record.name.removeprefix(ROOT_NAME + ".")
        return _TOKEN_RE.sub("bot<redacted>", super().format(record))


def setupLogging(level: str | None = None) -> None:
    """Configure the 'cosmicstorage' logger once. getLogger() calls this lazily, so import order never matters."""
    global _configured
    if _configured:
        return
    _configured = True

    root = logging.getLogger(ROOT_NAME)
    root.setLevel((level or os.environ.get("COSMICSTORAGE_LOG_LEVEL", "INFO")).upper())
    root.propagate = False                      # don't also print through the global root logger

    # A windowed PyInstaller build has no console: sys.stdout is None there, so log nowhere.
    stream = sys.stdout or sys.stderr
    if stream is None:
        root.addHandler(logging.NullHandler())
        return
    handler = logging.StreamHandler(stream)
    handler.setFormatter(_Formatter("%(asctime)s %(levelname)-7s %(topic)s: %(message)s", "%H:%M:%S"))
    root.addHandler(handler)


def getLogger(topic: str) -> logging.Logger:
    setupLogging()
    return logging.getLogger(f"{ROOT_NAME}.{topic}")
