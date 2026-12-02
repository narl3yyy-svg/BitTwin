"""Remembers the last synced state of a folder pair. Stored locally, never
uploaded.

Two-way sync uses it to tell a deletion apart from a new file; Scrub uses the
verified SHA-256 it keeps for every file pair known to be in sync.

Format version 2 (version 1 files are read too; their records simply have
no hash, i.e. "unknown"):

  {"version": 2, "left": uri, "right": uri,
   "entries": {rel: {"is_dir": false, "size": n, "lm": left mtime,
                     "rm": right mtime, "sha": hex, "vt": verified at}}}
"""

from __future__ import annotations

import hashlib
import json
import os

from .log import private_dir, private_open, state_dir

VERSION = 2


def _path(a: str, b: str) -> str:
    key = hashlib.sha256("\n".join(sorted([a, b])).encode()).hexdigest()[:32]
    d = private_dir(os.path.join(state_dir(), "pairs"))
    return os.path.join(d, key + ".json")


def load(left_uri: str, right_uri: str) -> dict:
    try:
        with open(_path(left_uri, right_uri), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    entries = data.get("entries", {})
    if data.get("left") == right_uri and data.get("right") == left_uri:
        # stored with the sides swapped
        for rec in entries.values():
            if "lm" in rec:
                rec["lm"], rec["rm"] = rec["rm"], rec["lm"]
    return entries


def save(left_uri: str, right_uri: str, entries: dict) -> None:
    path = _path(left_uri, right_uri)
    tmp = path + ".tmp"
    with private_open(tmp, "w") as f:
        json.dump({"version": VERSION, "left": left_uri, "right": right_uri, "entries": entries}, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


# ------------------------------------------------- keyed by side identity
def identity(fs) -> str:
    """The history key of a side: filesystem UUID + path for local folders
    (see identity.py), user@host:port/path for SFTP."""
    ident = getattr(fs, "identity", None)
    return ident if isinstance(ident, str) and ident else fs.uri


def _migrate(old_l: str, old_r: str, new_l: str, new_r: str) -> None:
    """Move a history file stored under the old (mount path) key to the new
    identity key, once. Nothing happens if the new file already exists."""
    new_path = _path(new_l, new_r)
    old_path = _path(old_l, old_r)
    if old_path == new_path or os.path.exists(new_path) or not os.path.exists(old_path):
        return
    try:
        with open(old_path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return
    swapped = data.get("left") == old_r and data.get("right") == old_l
    entries = data.get("entries", {})
    if swapped:
        save(new_r, new_l, entries)
    else:
        save(new_l, new_r, entries)
    try:
        os.remove(old_path)
    except OSError:
        pass


def load_for(lfs, rfs) -> dict:
    lid, rid = identity(lfs), identity(rfs)
    _migrate(lfs.uri, rfs.uri, lid, rid)
    return load(lid, rid)


def save_for(lfs, rfs, entries: dict) -> None:
    save(identity(lfs), identity(rfs), entries)
