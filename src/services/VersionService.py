"""Version history of the file list, so that two copies of it can be compared (see docs/GOOGLE_DRIVE.md).

A VERSION is one state of the database. It has an id, the ids of the version(s) it was made from (two after a
merge), a sequence number (1 + the highest of its parents', so a higher number is later on the same line), the
time and the computer. All versions together form a history like git's:

    A is UPSTREAM of B (newer)  <=>  B is among A's ancestors.   Neither one among the other's  <=>  DIVERGED.

The sequence number alone cannot tell this: two computers can both make "version 5".

STORAGE, all in dataDir() (the schema is untouched on purpose: a changed schema erases the database):
    sync_state.json          {"head": current version id, "tag": ..., "versions": {id: {...}}}
    sync_bases/<id>.json     the file list of versions that were shared, the common starting point for merging
Every *.csbackup carries the history up to its own version in history.json.

`tag` is also written into the database file's header (PRAGMA application_id). If they differ, the database is
not the one this history describes (erased after an app update, deleted, swapped by hand): the history is
forgotten, so the next sync merges instead of treating the new database as a newer version of the old one.
"""
import hashlib
import json
import os
import platform
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path

from core.logger import getLogger
from core.paths import dataDir
from services.DatabaseService import treeHash

log = getLogger("version")

STATE_FILE = "sync_state.json"
BASES_DIR = "sync_bases"
KEPT_BASES = 30

SAME, OLDER, NEWER, DIVERGED = "same", "older", "newer", "diverged"

lock = threading.RLock()    #hold it from loading the history to saving it: sync runs on its own thread


def writeJson(path: Path, value):
    """Atomic write, readable by the owner only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.unlink(missing_ok=True)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(value, f)
    os.replace(temp, path)


def readJson(path: Path) -> dict:
    """{} if the file is missing or unreadable."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def ancestors(versions: dict, head: str | None) -> set[str]:
    """`head` and everything it was made from."""
    found, pending = set(), [head] if head else []
    while pending:
        vid = pending.pop()
        if vid not in found:
            found.add(vid)
            pending.extend(versions.get(vid, {}).get("parents", []))
    return found


def relation(versions: dict, head: str, other: str) -> str:
    """What `head` is compared to `other`: SAME, OLDER (an ancestor), NEWER (upstream) or DIVERGED."""
    if head == other:
        return SAME
    if head in ancestors(versions, other):
        return OLDER
    if other in ancestors(versions, head):
        return NEWER
    return DIVERGED


def makeVersion(versions: dict, parents: list[str], contentHash: str, versionId: str | None = None) -> str:
    """Add a version to `versions` and return its id."""
    versionId = versionId or secrets.token_hex(16)
    versions.setdefault(versionId, {
        "parents": parents,
        "seq": 1 + max((versions.get(p, {}).get("seq", 0) for p in parents), default=0),
        "created": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "device": platform.node(),
        "hash": contentHash,
    })
    return versionId


def mergeVersionId(parents: list[str], contentHash: str) -> str:
    """The id of a merge depends only on what was merged and the result, so two computers that merge the
    same two versions independently end up with the same version."""
    return hashlib.sha256(json.dumps([sorted(parents), contentHash]).encode()).hexdigest()[:32]


class History:
    """This computer's history. Load, use, save() - do not keep an instance around."""

    def __init__(self):
        state = readJson(dataDir() / STATE_FILE)
        self.head: str | None = state.get("head")
        self.tag: int = state.get("tag", 0)
        self.versions: dict = state.get("versions", {})

    def save(self):
        writeJson(dataDir() / STATE_FILE, {"head": self.head, "tag": self.tag, "versions": self.versions})

    def commit(self, tree: dict, tag: int) -> str | None:
        """Make sure `head` describes `tree`, the content of the live database whose application_id is `tag`.
        Local changes since the last time become one new version. A never-used, empty database gets none."""
        if self.head is not None and (tag != self.tag or self.head not in self.versions):
            log.warning("The database was replaced outside of sync: starting a new history")
            self.head, self.versions = None, {}
        if self.head is None:
            if not tree:
                return None
        elif self.versions[self.head]["hash"] == treeHash(tree):
            return self.head
        self.head = makeVersion(self.versions, [self.head] if self.head else [], treeHash(tree))
        self.tag = tag
        self.save()
        return self.head

    def stamp(self) -> dict | None:
        """history.json of a backup of the current head: the head and its ancestors only."""
        if self.head is None:
            return None
        wanted = ancestors(self.versions, self.head)
        return {"head": self.head, "versions": {v: self.versions[v] for v in wanted if v in self.versions}}


def newTag() -> int:
    return secrets.randbelow(2**31 - 1) + 1


def reset():
    """Forget the history (after a manual import): the next sync merges with the Drive copy, losing nothing."""
    with lock:
        (dataDir() / STATE_FILE).unlink(missing_ok=True)


# ------------------------------------------------------------- merge bases

def saveBase(versionId: str, tree: dict):
    folder = dataDir() / BASES_DIR
    writeJson(folder / f"{versionId}.json", {str(i): n for i, n in tree.items()})
    for old in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[KEPT_BASES:]:
        old.unlink(missing_ok=True)


def loadBase(versionId: str) -> dict | None:
    path = dataDir() / BASES_DIR / f"{versionId}.json"
    if not path.is_file():
        return None
    return {int(i): n for i, n in readJson(path).items()}
