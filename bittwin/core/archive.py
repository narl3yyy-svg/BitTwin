"""The safety archive: list, restore and (only when asked) prune.

Every sync that replaces or removes a file keeps the old version under
<side>/.bittwin-archive/<YYYY-MM-DD_HHMMSS>/<original path>. This module
lists those runs, restores files with the normal verified copy, and deletes
old runs when the user explicitly asks. Nothing here ever runs by itself.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from .executor import Executor
from .log import RunLog
from .model import ARCHIVE_DIR, TEMP_SUFFIX, Cancelled, Entry, Options, SyncError, UnsafePath

STAMP_FORMAT = "%Y-%m-%d_%H%M%S"


@dataclass
class ArchiveRun:
    stamp: str
    files: list[Entry] = field(default_factory=list)   # rel = path inside the run

    @property
    def count(self) -> int:
        return len(self.files)

    @property
    def size(self) -> int:
        return sum(e.size for e in self.files)

    @property
    def when(self) -> Optional[float]:
        try:
            return time.mktime(time.strptime(self.stamp, STAMP_FORMAT))
        except ValueError:
            return None


def _check_root(fs) -> bool:
    st = fs.stat(ARCHIVE_DIR)
    if st is None:
        return False
    if st.is_link or not st.is_dir:
        raise UnsafePath(f"'{ARCHIVE_DIR}' is not a real folder - refusing to touch it")
    return True


def list_runs(fs, cancel: Optional[Callable[[], bool]] = None) -> list[ArchiveRun]:
    """Archive runs on one side, oldest first."""
    if not _check_root(fs):
        return []
    runs: dict[str, ArchiveRun] = {}
    prefix = ARCHIVE_DIR + "/"
    for rel, e in fs.scan([], cancel, start=ARCHIVE_DIR).items():
        inner = rel[len(prefix):]
        stamp, _, path = inner.partition("/")
        run = runs.setdefault(stamp, ArchiveRun(stamp))
        if path and not e.is_dir and not e.is_link and not path.endswith(TEMP_SUFFIX):
            run.files.append(Entry(path, False, e.size, e.mtime, e.mode))
    for r in runs.values():
        r.files.sort(key=lambda e: e.rel)
    return [runs[k] for k in sorted(runs)]


def usage(fs, cancel=None) -> tuple[int, int, int]:
    """(runs, files, bytes) used by the archive on one side."""
    runs = list_runs(fs, cancel)
    return len(runs), sum(r.count for r in runs), sum(r.size for r in runs)


@dataclass
class RestoreResult:
    restored: list[str] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)
    log_path: str = ""


def restore(fs, stamp: str, paths: Optional[list[str]] = None,
            cancel: Optional[Callable[[], bool]] = None) -> RestoreResult:
    """Copy archived files back to their original paths with the verified
    copy (temp file -> fsync -> read back -> atomic rename). A file that
    is there now is archived first. The archived copy stays where it is.
    paths=None restores the whole run."""
    runs = {r.stamp: r for r in list_runs(fs, cancel)}
    if stamp not in runs:
        raise SyncError(f"Archive run '{stamp}' not found")
    wanted = [e.rel for e in runs[stamp].files]
    if paths is not None:
        missing = sorted(set(paths) - set(wanted))
        if missing:
            raise SyncError(f"Not in archive run '{stamp}': {', '.join(missing[:5])}")
        wanted = [p for p in wanted if p in set(paths)]
    log = RunLog(f"restore from archive run {stamp}")
    log.line("SIDE", fs.display)
    res = RestoreResult(log_path=log.path)
    ex = Executor(fs, fs, Options(archive=True), log, cancel)
    try:
        for rel in wanted:
            if cancel and cancel():
                raise Cancelled()
            src = f"{ARCHIVE_DIR}/{stamp}/{rel}"
            try:
                cur = fs.stat(rel)
                if cur is not None and (cur.is_dir or cur.is_link):
                    raise SyncError("A folder or link is in the way - move it first")
                if cur is not None:
                    if fs.stat(ex._archive_rel(rel)) is not None:
                        raise SyncError("Restored twice within one second - try again")
                    ex._keep_in_archive("L", rel)
                ex._copy_within(fs, src, rel)
                res.restored.append(rel)
                log.line("RESTORED", src, "->", rel, "VERIFIED")
            except Cancelled:
                raise
            except Exception as exc:  # record and continue
                res.errors.append((rel, str(exc) or exc.__class__.__name__))
                log.line("FAILED", rel, str(exc))
    finally:
        log.close()
    return res


def prune_plan(runs: list[ArchiveRun], older_than_days: Optional[float] = None,
               keep_last: Optional[int] = None,
               now: Optional[float] = None) -> list[ArchiveRun]:
    """Which runs a prune would delete. A run is deleted if it is older than
    older_than_days, or not among the newest keep_last runs (either rule may
    be left out). Runs whose date can't be read are never deleted by age."""
    now = time.time() if now is None else now
    doomed: dict[str, ArchiveRun] = {}
    if older_than_days is not None:
        limit = now - older_than_days * 86400
        for r in runs:
            if r.when is not None and r.when < limit:
                doomed[r.stamp] = r
    if keep_last is not None:
        ordered = sorted(runs, key=lambda r: r.stamp)
        for r in ordered[:max(0, len(ordered) - keep_last)]:
            doomed[r.stamp] = r
    return [doomed[k] for k in sorted(doomed)]


def delete_runs(fs, stamps: list[str], cancel: Optional[Callable[[], bool]] = None) -> int:
    """Permanently delete whole archive runs. Returns files deleted."""
    if not stamps or not _check_root(fs):
        return 0
    log = RunLog("prune archive")
    log.line("SIDE", fs.display)
    deleted = 0
    try:
        for stamp in stamps:
            if "/" in stamp or stamp in ("", ".", ".."):
                raise UnsafePath(f"Bad archive run name: {stamp!r}")
            base = f"{ARCHIVE_DIR}/{stamp}"
            st = fs.stat(base)
            if st is None:
                continue
            if st.is_link or not st.is_dir:
                raise UnsafePath(f"'{base}' is not a real folder - refusing to delete it")
            entries = fs.scan([], cancel, start=base)
            for e in sorted(entries.values(), key=lambda e: e.rel.count("/"), reverse=True):
                if cancel and cancel():
                    raise Cancelled()
                if e.is_dir:
                    fs.rmdir(e.rel)
                else:
                    fs.remove(e.rel)
                    deleted += 1
            fs.rmdir(base)
            log.line("PRUNED", base, f"{len(entries)} items")
    finally:
        log.close()
    return deleted
