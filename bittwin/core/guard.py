"""Plan statistics and the mass-deletion guard, shared by the GUI and the CLI.

The guard exists for the classic sync accident: the source drive isn't
mounted, its mount folder is empty, and a Mirror would faithfully make the
target "an exact copy" - of nothing. The archive softens such accidents, but
the guard applies with the archive on as well.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from .model import Action, Direction, Options, PlanItem, SyncMode

# Folders where desktop environments mount removable drives.
_MEDIA_PREFIXES = ("/media/", "/run/media/", "/mnt/")


def plan_stats(items: list[PlanItem]) -> dict:
    s = {"ltr": 0, "ltr_bytes": 0, "rtl": 0, "rtl_bytes": 0, "mk_l": 0, "mk_r": 0,
         "del_l": 0, "del_r": 0, "mv_l": 0, "mv_r": 0, "skip": 0, "equal": 0}
    for it in items:
        a = it.action
        if a == Action.MOVE_RIGHT:
            s["mv_r"] += 1
        elif a == Action.MOVE_LEFT:
            s["mv_l"] += 1
        elif a == Action.COPY_LTR:
            s["ltr"] += 1
            s["ltr_bytes"] += it.copy_bytes
        elif a == Action.COPY_RTL:
            s["rtl"] += 1
            s["rtl_bytes"] += it.copy_bytes
        elif a == Action.MKDIR_RIGHT:
            s["mk_r"] += 1
        elif a == Action.MKDIR_LEFT:
            s["mk_l"] += 1
        elif a == Action.DELETE_LEFT:
            s["del_l"] += 1
        elif a == Action.DELETE_RIGHT:
            s["del_r"] += 1
        elif a == Action.SKIP:
            s["skip"] += 1
        else:
            s["equal"] += 1
    return s


@dataclass
class DeletionGuard:
    # Sync is blocked until the user explicitly confirms removing everything.
    empty_source: list[str] = field(default_factory=list)
    # Sync needs a second confirmation.
    mass_delete: list[str] = field(default_factory=list)
    removed_left: int = 0
    removed_right: int = 0

    @property
    def blocked(self) -> bool:
        return bool(self.empty_source)

    @property
    def needs_second_confirmation(self) -> bool:
        return bool(self.empty_source or self.mass_delete)

    @property
    def messages(self) -> list[str]:
        return self.empty_source + self.mass_delete


def unmounted_hint(fs) -> str:
    """Why an empty local root looks like a drive that isn't there."""
    root = getattr(fs, "root", None)
    if getattr(fs, "kind", "") != "local" or not root:
        return ""
    try:
        if os.path.ismount(root):
            return " It is an empty mount point."
    except OSError:
        return ""
    real = os.path.realpath(root) + "/"
    if real.startswith(_MEDIA_PREFIXES):
        return " It is a folder for a removable drive - is the drive plugged in and mounted?"
    return ""


def side_hints(lfs, rfs) -> dict:
    return {"L": unmounted_hint(lfs) if lfs is not None else "",
            "R": unmounted_hint(rfs) if rfs is not None else ""}


def deletion_guard(items: list[PlanItem], opts: Options, lfs=None, rfs=None,
                   hints: dict | None = None) -> DeletionGuard:
    """Check a plan before it runs. lfs/rfs (or precomputed hints, as from
    side_hints()) only improve the message for an empty side."""
    g = DeletionGuard()
    files = {"L": 0, "R": 0}
    entries = {"L": 0, "R": 0}
    removed = {"L": 0, "R": 0}
    for it in items:
        for side, e in (("L", it.left), ("R", it.right)):
            if e is not None:
                entries[side] += 1
                if not e.is_dir:
                    files[side] += 1
        if it.action == Action.DELETE_LEFT and not it.is_dir:
            removed["L"] += 1
        elif it.action == Action.DELETE_RIGHT and not it.is_dir:
            removed["R"] += 1
    g.removed_left, g.removed_right = removed["L"], removed["R"]
    name = {"L": "left", "R": "right"}
    hints = hints or side_hints(lfs, rfs)
    dels = {"L": [it for it in items if it.action == Action.DELETE_LEFT],
            "R": [it for it in items if it.action == Action.DELETE_RIGHT]}
    for target, source in (("R", "L"), ("L", "R")):
        if not dels[target]:
            continue
        one_way_source = (opts.mode == SyncMode.MIRROR and
                          (source == "L") == (opts.direction == Direction.LEFT_TO_RIGHT))
        if entries[source] == 0 and (one_way_source or opts.mode == SyncMode.TWO_WAY):
            g.empty_source.append(
                f"The {name[source]} side is empty, so this sync would remove everything "
                f"on the {name[target]} ({len(dels[target]):,} items)."
                + hints.get(source, ""))
            continue
        n, total = removed[target], files[target]
        pct = 100.0 * n / total if total else 0.0
        if n > opts.mass_delete_count or (n >= opts.mass_delete_min
                                          and pct > opts.mass_delete_percent):
            what = "archive" if opts.archive else "permanently delete"
            g.mass_delete.append(
                f"This sync would {what} {n:,} of the {total:,} files on the "
                f"{name[target]} ({pct:.0f}%).")
    return g


