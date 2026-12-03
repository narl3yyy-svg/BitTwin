"""Compare two scanned trees and decide what to do with every path."""

from __future__ import annotations

import time
from typing import Callable, Optional

from .fscaps import name_problem, reserved_name
from .model import (Action, Cancelled, CompareMethod, Direction, Entry, FSCaps, Options,
                    PlanItem, Status, SyncMode, newer_wins_effective)

Baseline = dict[str, dict]


def _parent_dirs(rel: str):
    while "/" in rel:
        rel = rel.rsplit("/", 1)[0]
        yield rel


# Actions that write a name onto a side.
_WRITES = {"L": (Action.COPY_RTL, Action.MKDIR_LEFT), "R": (Action.COPY_LTR, Action.MKDIR_RIGHT)}


def _caps_of(fs) -> FSCaps:
    fn = getattr(fs, "fs_capabilities", None)
    if fn is None:
        return FSCaps()
    try:
        return fn()
    except Exception:
        return FSCaps()


class Planner:
    def __init__(self, opts: Options, left_fs=None, right_fs=None,
                 cancel: Optional[Callable[[], bool]] = None,
                 hash_progress: Optional[Callable[[str, int], None]] = None,
                 caps: Optional[dict] = None):
        self.opts = opts
        self.left_fs = left_fs
        self.right_fs = right_fs
        self.cancel = cancel
        self.hash_progress = hash_progress
        self.caps = caps or {"L": _caps_of(left_fs), "R": _caps_of(right_fs)}

    # ------------------------------------------------------------ helpers
    def _time_eq(self, a: float, b: float) -> bool:
        return abs(a - b) <= self.opts.time_tolerance

    def _digest(self, fs, e: Entry) -> str:
        if e.digest is None:
            cb = (lambda n: self.hash_progress(e.rel, n)) if self.hash_progress else None
            e.digest, _ = fs.hash_file(e.rel, uncached=True, progress=cb, cancel=self.cancel)
        return e.digest

    def files_equal(self, l: Entry, r: Entry) -> bool:
        if l.size != r.size:
            return False
        if self.opts.compare == CompareMethod.CONTENT:
            return self._digest(self.left_fs, l) == self._digest(self.right_fs, r)
        return self._time_eq(l.mtime, r.mtime)

    def _diff_status(self, l: Entry, r: Entry) -> Status:
        if self._time_eq(l.mtime, r.mtime):
            return Status.DIFFERENT
        return Status.LEFT_NEWER if l.mtime > r.mtime else Status.RIGHT_NEWER

    def _changed(self, e: Entry, base: dict, side: str) -> bool:
        if base.get("is_dir") != e.is_dir:
            return True
        if e.is_dir:
            return False
        return e.size != base.get("size") or not self._time_eq(e.mtime, base.get(side, 0.0))

    # ----------------------------------------------------------------- main
    def build(self, left: dict[str, Entry], right: dict[str, Entry],
              baseline: Optional[Baseline] = None) -> list[PlanItem]:
        baseline = baseline or {}
        items: list[PlanItem] = []
        for rel, l, r, collision in self._pairs(left, right):
            if self.cancel and self.cancel():
                raise Cancelled()
            if l is not None and r is not None and l.rel == r.rel:
                r.rel = l.rel = rel   # one string per path instead of three
            if collision:
                items.append(PlanItem(rel, l, r, Status.NAME_COLLISION, Action.SKIP,
                                      note=collision, blocked=self._all_writes()))
                continue
            if (l and l.is_link) or (r and r.is_link):
                items.append(PlanItem(rel, l, r, Status.SYMLINK, Action.SKIP,
                                      note="Symbolic links are not synced"))
                continue
            if self.opts.mode == SyncMode.TWO_WAY:
                it = self._two_way(rel, l, r, baseline.get(rel))
            else:
                it = self._one_way(rel, l, r)
            self._check_names(it)
            if l and r and l.rel != r.rel and it.status == Status.EQUAL:
                it.note = f"Same file - the name differs only in case ('{l.rel}' / '{r.rel}')"
            items.append(it)
        if self.opts.mode != SyncMode.UPDATE:   # Update never removes the old path
            self._detect_moves(items, baseline)
        if self.opts.mode == SyncMode.TWO_WAY:
            self._fix_two_way_dirs(items)
        return items

    # ---------------------------------------------------------------- moves
    def _detect_moves(self, items: list[PlanItem], baseline: Baseline) -> None:
        """A file that disappeared from one path while a file with the same
        size and SHA-256 appeared at another path on the same side was moved
        or renamed: rename it on the other side instead of copying it again
        and deleting the old one.

        The old copy must still be exactly as recorded in the history (size,
        mtime and stored hash); the new path is hashed on its side (only for
        size matches). The executor re-checks the old copy's hash before
        renaming and falls back to a normal copy if it differs."""
        gone: dict[tuple[str, int], list[PlanItem]] = {}
        for it in items:
            if it.is_dir or it.action not in (Action.DELETE_LEFT, Action.DELETE_RIGHT):
                continue
            side = "L" if it.action == Action.DELETE_LEFT else "R"
            e = it.left if side == "L" else it.right
            rec = baseline.get(it.rel)
            if (e is None or e.is_link or e.size == 0 or not rec or not rec.get("sha")
                    or rec.get("is_dir") or rec.get("size") != e.size
                    or abs(rec.get("lm" if side == "L" else "rm", -1.0) - e.mtime) > 1e-6):
                continue
            gone.setdefault((side, e.size), []).append(it)
        if not gone:
            return
        for it in items:
            if it.action == Action.COPY_LTR and it.right is None:
                side, src_fs, e = "R", self.left_fs, it.left
            elif it.action == Action.COPY_RTL and it.left is None:
                side, src_fs, e = "L", self.right_fs, it.right
            else:
                continue
            cands = gone.get((side, e.size))
            if not cands or src_fs is None:
                continue
            if self.cancel and self.cancel():
                raise Cancelled()
            try:
                digest = self._digest(src_fs, e)
            except OSError:
                continue
            for old in cands:
                if baseline[old.rel]["sha"] == digest:
                    cands.remove(old)
                    it.action = it.suggested = Action.MOVE_RIGHT if side == "R" else Action.MOVE_LEFT
                    it.status = Status.MOVED
                    it.move_from, it.move_hash = old.rel, digest
                    it.note = f"Moved from '{old.rel}' - renamed instead of copied again"
                    old.alt_action = old.action
                    old.action = old.suggested = Action.NONE
                    old.moved_to = it.rel
                    old.note = f"Moved to '{it.rel}'"
                    break

    # ------------------------------------------ case-insensitive targets
    def _all_writes(self) -> frozenset:
        return frozenset(a for side in ("L", "R") if self.caps[side].case_insensitive
                         for a in _WRITES[side])

    def _pairs(self, left: dict[str, Entry], right: dict[str, Entry]):
        """(rel, left entry, right entry, collision note) for every path.

        On a case-insensitive side, 'Photo.JPG' and 'photo.jpg' are one file,
        so paths are matched by their case-folded form: a case-only difference
        is the same file (not a copy plus a delete), and two source names that
        would land on the same target name are a collision, never merged."""
        ci_l = self.caps["L"].case_insensitive
        ci_r = self.caps["R"].case_insensitive
        if not (ci_l or ci_r):
            for rel in sorted(set(left) | set(right)):
                yield rel, left.get(rel), right.get(rel), ""
            return
        groups: dict[str, tuple[list, list]] = {}
        for rel in left:
            groups.setdefault(rel.casefold(), ([], []))[0].append(rel)
        for rel in right:
            groups.setdefault(rel.casefold(), ([], []))[1].append(rel)
        collided = {k for k, (ls, rs) in groups.items()
                    if (len(ls) > 1 and ci_r) or (len(rs) > 1 and ci_l)}

        def collided_parent(key: str) -> str:
            for p in _parent_dirs(key):
                if p in collided:
                    return p
            return ""

        out = []
        for key, (ls, rs) in groups.items():
            names = sorted(set(ls) | set(rs))
            if key in collided:
                note = ("Names differ only in upper/lower case (" + ", ".join(names) +
                        ") - the target can't tell them apart. Rename one of them")
                out += [(n, left.get(n), right.get(n), note) for n in names]
                continue
            parent = collided_parent(key)
            if parent:
                note = "Inside a folder whose name collides by case - rename that folder first"
                out += [(n, left.get(n), right.get(n), note) for n in names]
                continue
            if len(ls) == 1 and len(rs) == 1 and ls[0] != rs[0]:
                # The same file; use the name of the case-sensitive side.
                rel = rs[0] if (ci_l and not ci_r) else ls[0]
                out.append((rel, left[ls[0]], right[rs[0]], ""))
                continue
            out += [(n, left.get(n), right.get(n), "") for n in names]
        out.sort(key=lambda t: t[0])
        yield from out

    def _check_names(self, it: PlanItem) -> None:
        """Names the target filesystem cannot store are skipped up front
        (otherwise the copy fails, or a trailing dot is silently dropped and
        the next sync deletes the result)."""
        for side in ("L", "R"):
            if it.action not in _WRITES[side]:
                continue
            if self.caps[side].restricted_names:
                problem = name_problem(it.rel)
                if problem:
                    it.status = Status.INVALID_NAME
                    it.action = it.suggested = Action.SKIP
                    it.note = problem + " - rename it on the source"
                    it.blocked = frozenset(_WRITES[side])
                    return
                dev = reserved_name(it.rel)
                if dev:
                    it.note = (f"'{dev}' is a reserved device name on Windows - Linux can "
                               "store it, but Windows won't open it")

    # --------------------------------------------------- mirror / update
    def _one_way(self, rel, l, r) -> PlanItem:
        ltr = self.opts.direction == Direction.LEFT_TO_RIGHT
        src, dst = (l, r) if ltr else (r, l)
        copy = Action.COPY_LTR if ltr else Action.COPY_RTL
        mkdir = Action.MKDIR_RIGHT if ltr else Action.MKDIR_LEFT
        delete = Action.DELETE_RIGHT if ltr else Action.DELETE_LEFT
        src_only = Status.LEFT_ONLY if ltr else Status.RIGHT_ONLY
        dst_only = Status.RIGHT_ONLY if ltr else Status.LEFT_ONLY
        mirror = self.opts.mode == SyncMode.MIRROR

        if src and not dst:
            return PlanItem(rel, l, r, src_only, mkdir if src.is_dir else copy)
        if dst and not src:
            if mirror:
                return PlanItem(rel, l, r, dst_only, delete,
                                note="Not in source - removed by mirror")
            return PlanItem(rel, l, r, dst_only, Action.NONE, note="Only in target - kept")
        # both exist
        if src.is_dir and dst.is_dir:
            return PlanItem(rel, l, r, Status.EQUAL, Action.NONE)
        if src.is_dir != dst.is_dir:
            if mirror:
                return PlanItem(rel, l, r, Status.TYPE_MISMATCH,
                                mkdir if src.is_dir else copy,
                                note="File/folder type differs - target replaced")
            return PlanItem(rel, l, r, Status.TYPE_MISMATCH, Action.SKIP,
                            note="File/folder type differs")
        if self.files_equal(l, r):
            return PlanItem(rel, l, r, Status.EQUAL, Action.NONE)
        status = self._diff_status(l, r)
        if mirror:
            return PlanItem(rel, l, r, status, copy)
        src_newer = Status.LEFT_NEWER if ltr else Status.RIGHT_NEWER
        if status == src_newer:
            return PlanItem(rel, l, r, status, copy)
        if status == Status.DIFFERENT:
            return PlanItem(rel, l, r, status, Action.SKIP,
                            note="Same time but different content - review")
        return PlanItem(rel, l, r, status, Action.SKIP, note="Target is newer - kept")

    # ------------------------------------------------------------ two-way
    def _two_way(self, rel, l, r, base) -> PlanItem:
        if l and r:
            if l.is_dir and r.is_dir:
                return PlanItem(rel, l, r, Status.EQUAL, Action.NONE)
            if l.is_dir != r.is_dir:
                return PlanItem(rel, l, r, Status.TYPE_MISMATCH, Action.SKIP,
                                note="File on one side, folder on the other - resolve manually")
            if self.files_equal(l, r):
                return PlanItem(rel, l, r, Status.EQUAL, Action.NONE)
            status = self._diff_status(l, r)
            if base and not base.get("is_dir"):
                cl, cr = self._changed(l, base, "lm"), self._changed(r, base, "rm")
                if cl and not cr:
                    return PlanItem(rel, l, r, status, Action.COPY_LTR, note="Changed on left")
                if cr and not cl:
                    return PlanItem(rel, l, r, status, Action.COPY_RTL, note="Changed on right")
            return self._conflict(rel, l, r, status,
                                  "Changed on both sides" if base else "Differs - no sync history yet")
        e = l or r
        on_left = l is not None
        if e.is_dir:
            # resolved later in _fix_two_way_dirs, once children are known
            if base and base.get("is_dir"):
                return PlanItem(rel, l, r, Status.DELETED_RIGHT if on_left else Status.DELETED_LEFT,
                                Action.DELETE_LEFT if on_left else Action.DELETE_RIGHT,
                                note="Folder deleted on the other side")
            return PlanItem(rel, l, r, Status.LEFT_ONLY if on_left else Status.RIGHT_ONLY,
                            Action.MKDIR_RIGHT if on_left else Action.MKDIR_LEFT)
        copy = Action.COPY_LTR if on_left else Action.COPY_RTL
        if base and not base.get("is_dir"):
            side = "lm" if on_left else "rm"
            if not self._changed(e, base, side):
                return PlanItem(rel, l, r,
                                Status.DELETED_RIGHT if on_left else Status.DELETED_LEFT,
                                Action.DELETE_LEFT if on_left else Action.DELETE_RIGHT,
                                note="Deleted on the other side")
            return PlanItem(rel, l, r, Status.CONFLICT, copy, suggested=copy,
                            note="Deleted on one side but modified on the other - restoring")
        return PlanItem(rel, l, r, Status.LEFT_ONLY if on_left else Status.RIGHT_ONLY, copy)

    def _conflict(self, rel, l, r, status, note) -> PlanItem:
        action = Action.SKIP
        if newer_wins_effective(self.opts):
            if status == Status.LEFT_NEWER:
                action = Action.COPY_LTR
            elif status == Status.RIGHT_NEWER:
                action = Action.COPY_RTL
        if action == Action.SKIP:
            note += " - choose which side to keep"
            if self.opts.conflict_newer_wins and not self.opts.archive:
                note += " (newer-wins is off while the archive is off)"
        else:
            note += " - newer file wins"
        return PlanItem(rel, l, r, Status.CONFLICT, action, note=note)

    def _fix_two_way_dirs(self, items: list[PlanItem]) -> None:
        """A folder may only be deleted if nothing inside it is being kept."""
        keep: set[str] = set()
        for it in items:
            if it.is_dir or it.moved_to:
                continue
            if it.action not in (Action.DELETE_LEFT, Action.DELETE_RIGHT):
                for p in _parent_dirs(it.rel):
                    keep.add(p)
        for it in items:
            if it.is_dir and it.is_delete and it.rel in keep:
                on_left = it.left is not None
                it.action = it.suggested = Action.MKDIR_RIGHT if on_left else Action.MKDIR_LEFT
                it.status = Status.LEFT_ONLY if on_left else Status.RIGHT_ONLY
                it.note = "Folder deleted on the other side but has new content - recreating"


# ------------------------------------------------------------------ baseline
def _same_state(rec: dict, l: Entry, r: Entry) -> bool:
    """Both files exactly as recorded (so a stored hash still applies)."""
    return (not rec.get("is_dir") and rec.get("size") == l.size == r.size
            and abs(rec.get("lm", -1.0) - l.mtime) < 1e-6
            and abs(rec.get("rm", -1.0) - r.mtime) < 1e-6)


def baseline_from_plan(items: list[PlanItem], old: Baseline, now: Optional[float] = None,
                       partial: bool = False) -> Baseline:
    """Snapshot of paths that are in sync after execution, with the verified
    SHA-256 and when it was verified wherever one is known.

    Anything that was not completed (skipped, failed, cancelled) keeps its
    previous record so nothing is mistaken for a deletion next time. With
    partial=True (a plan that covers only some paths, e.g. a repair) every
    other record is kept as it was."""
    now = time.time() if now is None else now
    new: Baseline = dict(old) if partial else {}
    for it in items:
        l, r = it.left, it.right
        if it.action == Action.NONE and it.moved_to and not it.done:
            if it.rel in old:     # its move did not happen: keep the history
                new[it.rel] = old[it.rel]
        elif it.action == Action.NONE:
            if l and r and it.status == Status.EQUAL:
                if l.is_dir:
                    new[it.rel] = _rec(l, r)
                elif l.digest and l.digest == r.digest:
                    new[it.rel] = _rec(l, r, l.digest, now)   # just hashed both sides
                else:
                    prev = old.get(it.rel)
                    if prev and prev.get("sha") and _same_state(prev, l, r):
                        new[it.rel] = _rec(l, r, prev["sha"], prev.get("vt"))
                    else:
                        new[it.rel] = _rec(l, r)
        elif it.done and not it.error:
            if it.action in (Action.COPY_LTR, Action.COPY_RTL, Action.MOVE_LEFT,
                             Action.MOVE_RIGHT, Action.MKDIR_LEFT, Action.MKDIR_RIGHT):
                nl, nr = it.left_after or l, it.right_after or r
                if nl and nr:
                    new[it.rel] = _rec(nl, nr, it.digest or None, now if it.digest else None)
            elif partial:
                new.pop(it.rel, None)
            # completed deletions simply drop out of the baseline
        elif it.rel in old:
            new[it.rel] = old[it.rel]
    return new


def _rec(l: Entry, r: Entry, sha: Optional[str] = None, vt: Optional[float] = None) -> dict:
    if l.is_dir:
        return {"is_dir": True}
    rec = {"is_dir": False, "size": l.size, "lm": l.mtime, "rm": r.mtime}
    if sha:
        rec["sha"] = sha
        if vt is not None:
            rec["vt"] = vt
    return rec
