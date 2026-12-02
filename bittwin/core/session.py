"""High level compare / sync entry points used by the GUI and the tests."""

from __future__ import annotations

from typing import Callable, Optional

import dataclasses

from . import baseline
from . import scrub as _scrub
from .executor import Executor
from .log import RunLog
from .model import Action, CompareMethod, Options, PlanItem, Status, Summary
from .planner import Planner, baseline_from_plan


def _apply(opts: Options, *sides) -> None:
    """Per-run backend settings that come from Options."""
    for fs in sides:
        if hasattr(fs, "server_hash"):
            fs.server_hash = bool(opts.server_hash)


def compare(lfs, rfs, opts: Options, cancel: Optional[Callable[[], bool]] = None,
            status: Optional[Callable[[str], None]] = None,
            hash_progress: Optional[Callable[[str, int], None]] = None) -> list[PlanItem]:
    say = status or (lambda m: None)
    _apply(opts, lfs, rfs)
    say("Scanning left side…")
    left = lfs.scan(opts.excludes, cancel, lambda d: say(f"Scanning left: {d or '/'}"))
    say("Scanning right side…")
    right = rfs.scan(opts.excludes, cancel, lambda d: say(f"Scanning right: {d or '/'}"))
    say("Comparing…")
    base = baseline.load_for(lfs, rfs)
    planner = Planner(opts, lfs, rfs, cancel, hash_progress)
    items = planner.build(left, right, base)
    if opts.compare == CompareMethod.CONTENT:
        # Both sides were just hashed: remember the hashes of identical files
        # (nothing else in the history changes).
        baseline.save_for(lfs, rfs, baseline_from_plan(items, base))
    return items


def synchronize(lfs, rfs, opts: Options, items: list[PlanItem],
                cancel: Optional[Callable[[], bool]] = None,
                progress: Optional[Callable[[dict], None]] = None,
                partial: bool = False, title: str = "") -> Summary:
    """Carry out a plan. The history (with verified hashes) is updated for
    every mode, not only two-way. partial=True: the plan covers only some
    paths (e.g. a repair), so the history of all other paths is kept."""
    _apply(opts, lfs, rfs)
    log = RunLog(title or f"sync mode={opts.mode.value} direction={opts.direction.value}")
    log.line("LEFT ", lfs.display)
    log.line("RIGHT", rfs.display)
    log.line("OPTIONS", f"compare={opts.compare.value} archive={opts.archive} "
             f"reverify_source={opts.reverify_source} tolerance={opts.time_tolerance}s "
             f"server_hash={opts.server_hash}")
    try:
        ex = Executor(lfs, rfs, opts, log, cancel, progress)
        summary = ex.run(items)
        old = baseline.load_for(lfs, rfs)
        baseline.save_for(lfs, rfs, baseline_from_plan(items, old, partial=partial))
        log.line("SUMMARY", f"copied={summary.copied} verified={summary.verified} "
                 f"bytes={summary.copied_bytes} deleted={summary.deleted} "
                 f"folders={summary.dirs_created} skipped={summary.skipped} "
                 f"failed={summary.failed} cancelled={summary.cancelled}")
    finally:
        log.close()
    summary.log_path = log.path
    return summary


def scrub(lfs, rfs, opts: Options, cancel: Optional[Callable[[], bool]] = None,
          status: Optional[Callable[[str], None]] = None,
          hash_progress: Optional[Callable[[str, int], None]] = None) -> _scrub.ScrubReport:
    """Re-read every file whose size and time still match the history and
    compare it with the stored SHA-256 (finds silent corruption)."""
    say = status or (lambda m: None)
    _apply(opts, lfs, rfs)
    say("Scanning left side…")
    left = lfs.scan(opts.excludes, cancel)
    say("Scanning right side…")
    right = rfs.scan(opts.excludes, cancel)
    say("Checking files against their stored hashes…")
    return _scrub.scrub(lfs, rfs, left, right, baseline.load_for(lfs, rfs),
                        cancel, hash_progress)


def repair_plan(report: _scrub.ScrubReport) -> list[PlanItem]:
    """Copy items that restore each repairable file from its good side."""
    items = []
    for it in report.items:
        way = it.repairable
        if not way:
            continue
        bad = "right" if way == "ltr" else "left"
        items.append(PlanItem(it.rel, it.left_entry, it.right_entry, Status.DIFFERENT,
                              Action.COPY_LTR if way == "ltr" else Action.COPY_RTL,
                              note=f"Corrupted on the {bad} - restoring from the good copy"))
    return items


def repair(lfs, rfs, opts: Options, report: _scrub.ScrubReport,
           cancel: Optional[Callable[[], bool]] = None,
           progress: Optional[Callable[[dict], None]] = None) -> tuple[list[PlanItem], Summary]:
    """Repair corrupted files from the side that still matches the stored
    hash, with the normal verified copy. The corrupted file is always kept in
    the archive (whatever the archive setting), in case it is wanted."""
    items = repair_plan(report)
    ropts = dataclasses.replace(opts, archive=True)
    summary = synchronize(lfs, rfs, ropts, items, cancel, progress, partial=True,
                          title="repair after scrub")
    return items, summary
