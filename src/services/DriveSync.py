"""Keeps the file list in step with the backups on Google Drive. No Qt here (see widgets/DriveController.py).

A sync is three steps, so that only the quick middle one has to happen while the user is not doing anything:

    plan = prepare()        network: look at the Drive, download what is new, decide (and merge)
    apply(plan)             local:   replace the live database; False if it changed since prepare()
    publish()               network: upload the current version if the Drive does not have it

For each newest version found on the Drive (there is more than one if two computers uploaded at once):
    it is upstream of ours (ours is its ancestor)   -> switch to it
    it is an ancestor of ours                       -> nothing to pull, ours gets uploaded
    diverged                                        -> three-way merge (services/MergeService.py)
Nothing here is encrypted: the Drive holds ordinary *.csbackup files.
"""
import configparser
import io
from dataclasses import dataclass, field

from core.config import optionalReadConfig, writeConfig
from core.logger import getLogger
from services import BackupService, CryptoService, VersionService
from services.DatabaseService import DatabaseManager, treeHash
from services.GoogleDrive import DriveClient, DriveError
from services.MergeService import merge
from services.VersionService import ancestors

log = getLogger("sync")

KEPT_ON_DRIVE = 20              #older backups are moved to the Drive's bin
_SHARED_SETTINGS = ("BOT_TOKEN", "CHAT_ID", "API_ID", "API_HASH", "LOCAL_MODE")


@dataclass
class Plan:
    """What apply() has to do."""
    baseHash: str                               #content of the database prepare() looked at
    head: str | None
    versions: dict
    tree: dict | None = None                    #new content, None = the database stays
    keys: list[bytes] = field(default_factory=list)
    adoptKey: bytes | None = None               #make this the current key (a computer with no files yet)
    settings: dict[str, str] = field(default_factory=dict)      #settings this computer lacks
    summary: str = "Already up to date."


def _botId(token: str | None) -> str:
    return (token or "").split(":")[0].strip()


def _settingsOf(config: bytes) -> configparser.SectionProxy | dict:
    parser = configparser.ConfigParser()
    parser.read_string(config.decode("utf-8"))
    return parser["TELEGRAM"] if "TELEGRAM" in parser else {}


def prepare() -> Plan:
    client = DriveClient()
    _, local, history = BackupService.currentVersion()
    versions = dict(history.versions)
    head, tree = history.head, local
    fresh = head is None and not local          #nothing on this computer to protect

    #1. Download the backups that have something we do not know. Newest first: it usually covers all the rest.
    covered = ancestors(versions, head)
    downloaded: dict[str, tuple[BackupService.Export, dict]] = {}
    for item in sorted(client.listBackups(), key=lambda f: f["seq"], reverse=True):
        if item["version"] in covered:
            continue
        export = BackupService.readExport(io.BytesIO(client.download(item["id"])))
        if export.stamp is None or export.stamp["head"] != item["version"]:
            raise DriveError(f"{item['name']} on the Drive has no usable version history.")
        theirBot = _botId(_settingsOf(export.config).get("BOT_TOKEN"))
        myBot = _botId(optionalReadConfig("TELEGRAM", "BOT_TOKEN"))
        if myBot and theirBot and myBot != theirBot:
            raise DriveError("The backup on the Drive belongs to a different Telegram bot, whose files this bot "
                             "cannot download. Nothing was changed.")
        versions.update(export.stamp["versions"])
        downloaded[item["version"]] = (export, BackupService.readTree(export.database))
        covered |= ancestors(versions, item["version"])

    heads = [v for v in downloaded
             if not any(v != other and v in ancestors(versions, other) for other in downloaded)]
    plan = Plan(baseHash=treeHash(local), head=head, versions=versions)
    for vid, (export, theirs) in downloaded.items():
        VersionService.saveBase(vid, theirs)
        plan.keys += [export.key, *export.otherKeys]

    #2. Fold the Drive's newest versions into ours
    merged = False
    for theirHead in sorted(heads, key=lambda v: (versions[v]["seq"], v)):
        export, theirs = downloaded[theirHead]
        for key, value in ((k, _settingsOf(export.config).get(k)) for k in _SHARED_SETTINGS):
            if value and not optionalReadConfig("TELEGRAM", "BOT_TOKEN"):
                plan.settings[key] = value
        if head is None and not tree:
            head, tree = theirHead, theirs
            if fresh:
                plan.adoptKey = export.key
        elif head is not None and head in ancestors(versions, theirHead):
            head, tree = theirHead, theirs
        elif head is None and treeHash(tree) == treeHash(theirs):
            head = theirHead
        else:
            base = {}
            common = ancestors(versions, head) & ancestors(versions, theirHead)
            for vid in sorted(common, key=lambda v: versions.get(v, {}).get("seq", 0), reverse=True):
                found = VersionService.loadBase(vid)
                if found is not None:
                    base = found
                    break
            tree = merge(base, tree, theirs)
            parents = [p for p in (head, theirHead) if p]
            head = VersionService.makeVersion(versions, parents, treeHash(tree),
                                              VersionService.mergeVersionId(parents, treeHash(tree)))
            merged = True

    if head != plan.head:
        plan.head = head
        plan.summary = ("Merged the changes from Google Drive with the ones on this computer." if merged
                        else "Updated to the newer version on Google Drive.")
        if treeHash(tree) != plan.baseHash:
            plan.tree = tree
    return plan


def apply(plan: Plan) -> bool:
    """False: the database changed after prepare(); prepare again."""
    with VersionService.lock:
        if treeHash(DatabaseManager.readTree()[0]) != plan.baseHash:
            return False
        if plan.tree is not None:
            BackupService.keepCopy(".before-sync")
            if not DatabaseManager().replaceTree(plan.tree, plan.baseHash):     #checks again, atomically
                return False
        if plan.adoptKey is not None:
            CryptoService.installKey(plan.adoptKey)
        for key in plan.keys:
            CryptoService.addKey(key)
        for key, value in plan.settings.items():
            writeConfig("TELEGRAM", key, value)
        if plan.head is not None:
            tree, tag = DatabaseManager.readTree()
            history = VersionService.History()
            history.head, history.versions, history.tag = plan.head, plan.versions, tag
            history.save()
            VersionService.saveBase(plan.head, tree)
    return True


def publish() -> bool:
    """Upload the current version unless the Drive has it. True if something was uploaded."""
    client = DriveClient()
    database, tree, history = BackupService.currentVersion()
    if history.head is None:
        return False                    #nothing was ever stored here
    files = client.listBackups()
    if any(f["version"] == history.head for f in files):
        return False
    version = history.versions[history.head]
    data = io.BytesIO()
    BackupService.writeBackup(data, database, history.stamp())
    when = version["created"].replace("-", "").replace(":", "")
    name = f"CosmicStorage-v{version['seq']:06d}-{when}-{history.head[:8]}{BackupService.EXPORT_SUFFIX}"
    client.upload(name, data.getvalue(), history.head, version["seq"])
    VersionService.saveBase(history.head, tree)
    log.info("Uploaded %s to Google Drive", name)

    #Only versions that the new one contains are removed, so a diverged copy is never lost before it was merged
    older = ancestors(history.versions, history.head)
    old = sorted((f for f in files if f["version"] in older), key=lambda f: f["seq"], reverse=True)
    for item in old[KEPT_ON_DRIVE - 1:]:
        try:
            client.trash(item["id"])
        except DriveError as e:
            log.warning("Could not remove an old backup: %s", e)
    return True


def syncNow(attempts: int = 3) -> str:
    """All three steps in a row (used when quitting). Returns a sentence describing what happened."""
    for _ in range(attempts):
        plan = prepare()
        if apply(plan):
            publish()
            return plan.summary
    raise DriveError("The file list kept changing during the sync.")
