"""Saved folder pairs: two sides plus how to sync them, under a name.

Stored in ~/.config/BitTwin/pairs.json, readable by your account only
(0600). Never holds secrets: SFTP sides are saved like saved connections
(host, port, user, key path, folder); passphrases stay in the system
keyring, if the user chose to save them at all. There is no scheduling of
any kind - a pair is only run when the user loads it (GUI) or runs it
(`bittwin pair run NAME`).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Optional

from .location import Location
from .log import private_open
from .model import DEFAULT_EXCLUDES, CompareMethod, Direction, Options, SyncMode

VERSION = 1


def pairs_path() -> str:
    from .fs_sftp import config_dir
    return os.path.join(config_dir(), "pairs.json")


@dataclass
class Pair:
    name: str
    left: Location
    right: Location
    mode: SyncMode = SyncMode.MIRROR
    direction: Direction = Direction.LEFT_TO_RIGHT
    compare: CompareMethod = CompareMethod.TIME_SIZE
    excludes: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDES))

    def to_dict(self) -> dict:
        return {"left": self.left.to_dict(), "right": self.right.to_dict(),
                "mode": self.mode.value, "direction": self.direction.value,
                "compare": self.compare.value, "excludes": list(self.excludes)}

    @classmethod
    def from_dict(cls, name: str, d: dict) -> "Pair":
        return cls(name, Location.from_dict(d.get("left") or {}),
                   Location.from_dict(d.get("right") or {}),
                   SyncMode(d.get("mode", SyncMode.MIRROR.value)),
                   Direction(d.get("direction", Direction.LEFT_TO_RIGHT.value)),
                   CompareMethod(d.get("compare", CompareMethod.TIME_SIZE.value)),
                   [str(p) for p in d.get("excludes", DEFAULT_EXCLUDES)])

    def apply_to(self, opts: Options) -> Options:
        """Options for running this pair: the global settings (archive,
        retries, ...) with this pair's mode, direction, compare and excludes."""
        o = Options(**{**opts.__dict__, "excludes": list(self.excludes)})
        o.mode, o.direction, o.compare = self.mode, self.direction, self.compare
        for must in (".bittwin-archive", "*.bittwin-tmp"):
            if must not in o.excludes:
                o.excludes.insert(0, must)
        return o


def _read() -> dict:
    try:
        with open(pairs_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {"version": VERSION, "last": None, "pairs": {}}
    if not isinstance(data.get("pairs"), dict):
        data["pairs"] = {}
    return data


def _write(data: dict) -> None:
    path = pairs_path()
    tmp = path + ".tmp"
    with private_open(tmp, "w") as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def names() -> list[str]:
    return sorted(_read()["pairs"], key=str.casefold)


def load_all() -> list[Pair]:
    data = _read()["pairs"]
    out = []
    for name in sorted(data, key=str.casefold):
        try:
            out.append(Pair.from_dict(name, data[name]))
        except (ValueError, TypeError, KeyError):
            continue  # skip a damaged entry rather than losing the others
    return out


def get(name: str) -> Optional[Pair]:
    d = _read()["pairs"].get(name)
    if d is None:
        return None
    return Pair.from_dict(name, d)


def _check_name(name: str) -> str:
    name = name.strip()
    if not name or len(name) > 100 or any(ord(c) < 32 for c in name):
        raise ValueError("A pair name must be 1-100 printable characters.")
    return name


def save(pair: Pair) -> None:
    pair.name = _check_name(pair.name)
    data = _read()
    data["pairs"][pair.name] = pair.to_dict()
    data["last"] = pair.name
    _write(data)


def rename(old: str, new: str) -> None:
    new = _check_name(new)
    data = _read()
    if old not in data["pairs"]:
        raise KeyError(old)
    if new != old and new in data["pairs"]:
        raise ValueError(f"A pair named '{new}' already exists.")
    data["pairs"][new] = data["pairs"].pop(old)
    if data.get("last") == old:
        data["last"] = new
    _write(data)


def delete(name: str) -> None:
    data = _read()
    data["pairs"].pop(name, None)
    if data.get("last") == name:
        data["last"] = None
    _write(data)


def set_last(name: Optional[str]) -> None:
    data = _read()
    if name is None or name in data["pairs"]:
        data["last"] = name
        _write(data)


def last() -> Optional[str]:
    data = _read()
    name = data.get("last")
    return name if name in data["pairs"] else None
