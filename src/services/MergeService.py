"""Merge two diverged file lists (trees as returned by DatabaseManager.readTree). Pure functions, no I/O.

`base` is a common ancestor of both. With it a three-way merge can tell "added here" from "deleted there";
without it ({}) the result is the union of both and nothing is ever deleted.

WHAT A COLLISION MEANS, and what happens (a merge never loses an uploaded file that either side still wants):
  * deleted on one side, untouched on the other      -> deleted
  * deleted on one side, renamed/moved on the other  -> kept (a change beats a deletion)
  * folder deleted on one side, something new put in it on the other -> the folder comes back with the new item only
  * renamed/moved differently on both sides          -> the later change (modified_at) wins
  * moves that would put folders inside each other   -> the local move is undone
  * two different entries with one name in a folder  -> folders merge; the second file gets ' (2)'
  * the same upload added on both sides              -> one entry

IDENTITY: node ids are plain counters, so two computers give the same id to different files. An entry is
therefore recognised by what never changes (creation time, checksum, Telegram part ids), the id being only
the first guess.
"""
from pathlib import PurePath

ROOT_ID = 1
_ROOT = ("root", ROOT_ID)
_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")    #SQLite NOCASE is ASCII only


def _identity(n: dict) -> tuple:
    return n["created"], n["dir"], n["sha256"], tuple(p[2] for p in n["parts"])


def _match(left: dict, right: dict) -> dict[int, int]:
    """{left id: right id} of the entries that are the same thing."""
    pairs: dict[int, int] = {i: i for i, n in left.items() if i in right and _identity(right[i]) == _identity(n)}
    taken = set(pairs.values())
    #Then entries whose id changed in an earlier merge. Folders have little identity, so their name must agree too.
    for key, filesOnly in ((lambda n: (_identity(n), n["name"]), False), (_identity, True)):
        free: dict[tuple, list[int]] = {}
        for j in sorted(right):
            if j not in taken and not (filesOnly and right[j]["dir"]):
                free.setdefault(key(right[j]), []).append(j)
        for i in sorted(left):
            if i not in pairs and not (filesOnly and left[i]["dir"]) and free.get(key(left[i])):
                pairs[i] = free[key(left[i])].pop(0)
                taken.add(pairs[i])
    return pairs


def _keyed(tree: dict, keys: dict[int, tuple]) -> dict[tuple, dict]:
    """The tree re-indexed by merge keys, parents included."""
    return {keys[i]: {**n, "parent": _ROOT if n["parent"] == ROOT_ID else keys[n["parent"]]} for i, n in tree.items()}


def merge(base: dict, local: dict, remote: dict) -> dict:
    """The merged tree. Entries keep their `remote` ids where they have one (others have seen those)."""
    #1. One key per thing, in all three trees
    baseKeys = {i: ("base", i) for i in base}
    localKeys = {j: ("base", i) for i, j in _match(base, local).items()}
    remoteKeys = {j: ("base", i) for i, j in _match(base, remote).items()}
    newLocal = {i: n for i, n in local.items() if i not in localKeys}
    newRemote = {i: n for i, n in remote.items() if i not in remoteKeys}
    for i, j in _match(newLocal, newRemote).items():
        localKeys[i] = remoteKeys[j] = ("remote", j)
    localKeys.update({i: ("local", i) for i in local if i not in localKeys})
    remoteKeys.update({j: ("remote", j) for j in remote if j not in remoteKeys})
    b, l, r = _keyed(base, baseKeys), _keyed(local, localKeys), _keyed(remote, remoteKeys)

    def place(n):
        return n["parent"], n["name"]

    #2. Which entries survive, and where
    result: dict[tuple, dict] = {}
    fromLocal: set[tuple] = set()           #entries whose location is the local one and differs from the remote one

    def keep(k, n):
        result[k] = dict(n)
        if k in r and place(r[k]) != place(n):
            fromLocal.add(k)

    for k in sorted(set(l) | set(r)):
        mine, theirs, old = l.get(k), r.get(k), b.get(k)
        if mine and theirs:
            if place(mine) == place(theirs):
                keep(k, theirs)
            elif old and place(mine) == place(old):
                keep(k, theirs)
            elif old and place(theirs) == place(old):
                keep(k, mine)
            else:
                keep(k, mine if mine["modified"] > theirs["modified"] else theirs)
        else:
            only = mine or theirs
            if old is None or place(only) != place(old):
                keep(k, only)

    def reviveParents():
        pending = list(result)
        while pending:
            parent = result[pending.pop()]["parent"]
            if parent != _ROOT and parent not in result:
                result[parent] = dict(r.get(parent) or l.get(parent) or b[parent])
                pending.append(parent)

    reviveParents()

    #3. Break loops (A moved into B here, B into A there)
    def findLoop():
        for start in sorted(result):
            seen, k = [], start
            while k != _ROOT and k not in seen:
                seen.append(k)
                k = result[k]["parent"]
            if k != _ROOT:
                return seen[seen.index(k):]
        return None

    while loop := findLoop():
        k = next((k for k in loop if k in fromLocal), None)
        if k is not None:
            fromLocal.discard(k)
            result[k] = dict(r[k])
            reviveParents()
        else:
            result[loop[0]]["parent"] = _ROOT

    #4. One name per folder, top down (merging folders brings their children together)
    def priority(k):
        return 0 if k in b else 1 if k in r else 2, k

    children: dict[tuple, list[tuple]] = {}
    for k, n in result.items():
        children.setdefault(n["parent"], []).append(k)
    pending = [_ROOT]
    while pending:
        folder = pending.pop()
        names: dict[str, tuple] = {}
        used = {result[k]["name"].translate(_LOWER) for k in children.get(folder, [])}
        for k in sorted(children.get(folder, []), key=priority):
            n = result[k]
            name = n["name"].translate(_LOWER)
            other = names.get(name)
            if other is not None:
                o = result[other]
                sameUpload = (not n["dir"] and not o["dir"] and k not in b and other not in b
                              and (k in l) != (other in l) and (k in r) != (other in r)
                              and n["sha256"] == o["sha256"]
                              and [p[1:] for p in n["parts"]] == [p[1:] for p in o["parts"]])
                if (n["dir"] and o["dir"]) or sameUpload:
                    for child in children.pop(k, []):
                        result[child]["parent"] = other
                        children.setdefault(other, []).append(child)
                    del result[k]
                    continue
                path, number = PurePath(n["name"]), 2
                while True:
                    new = f"{n['name']} ({number})" if n["dir"] else f"{path.stem} ({number}){path.suffix}"
                    if new.translate(_LOWER) not in used:
                        break
                    number += 1
                n["name"], name = new, new.translate(_LOWER)
                used.add(name)
            names[name] = k
        pending.extend(k for k in names.values() if result[k]["dir"])

    #5. Back to numbers
    ids: dict[tuple, int] = {_ROOT: ROOT_ID}
    used = {ROOT_ID}
    remoteIds = {k: j for j, k in remoteKeys.items()}
    localIds = {k: i for i, k in localKeys.items()}
    order = sorted(result, key=lambda k: (k not in remoteIds, k))
    nextId = max([ROOT_ID, *base, *local, *remote]) + 1
    for k in order:
        wanted = remoteIds.get(k, localIds.get(k))
        if wanted is None or wanted in used:
            wanted, nextId = nextId, nextId + 1
        ids[k] = wanted
        used.add(wanted)
    return {ids[k]: {**result[k], "id": ids[k], "parent": ids[result[k]["parent"]]} for k in order}
