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
