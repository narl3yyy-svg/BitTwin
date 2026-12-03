"""Scrub: find silent corruption (bit rot) using the hashes kept in the history.

A file whose size and modification time are still exactly what they were when
BitTwin last verified it should still have the same SHA-256. If the content
hash differs anyway, nothing legitimately changed it: the storage corrupted it.
Each such file is re-read from the media (bypassing the page cache on local
drives) and compared with the stored hash.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from .model import Cancelled, Entry

# Per-side states
OK = "ok"                # matches the stored hash
CORRUPT = "corrupt"      # same size and time as recorded, different content
CHANGED = "changed"      # size or time differs from the record: edited, not checked
MISSING = "missing"      # not there any more
UNKNOWN = "unknown"      # no stored hash for this file
ERROR = "error"          # could not be read


@dataclass(slots=True)
class ScrubItem:
    rel: str
    left: str
    right: str
    left_entry: Optional[Entry] = None
    right_entry: Optional[Entry] = None
    sha: str = ""
    error: str = ""

    @property
    def corrupt(self) -> bool:
        return CORRUPT in (self.left, self.right)

    @property
    def repairable(self) -> str:
        """'ltr' / 'rtl' if one side is corrupt and the other still matches
        the stored hash, else ''."""
        if self.right == CORRUPT and self.left == OK:
            return "ltr"
        if self.left == CORRUPT and self.right == OK:
            return "rtl"
        return ""


@dataclass
class ScrubReport:
    items: list[ScrubItem] = field(default_factory=list)
    checked_files: int = 0      # files re-hashed (per side)
    checked_bytes: int = 0
    cancelled: bool = False

    def count(self, state: str) -> int:
        return sum(1 for it in self.items for s in (it.left, it.right) if s == state)

    @property
    def ok(self) -> int:
        return sum(1 for it in self.items if it.left == OK and it.right == OK)

    @property
    def corrupt_left(self) -> list[ScrubItem]:
        return [it for it in self.items if it.left == CORRUPT]

    @property
    def corrupt_right(self) -> list[ScrubItem]:
        return [it for it in self.items if it.right == CORRUPT]

    @property
    def corrupted(self) -> list[ScrubItem]:
        return [it for it in self.items if it.corrupt]

    @property
    def unknown(self) -> int:
        return sum(1 for it in self.items if it.left == UNKNOWN)

    @property
    def errors(self) -> list[ScrubItem]:
        return [it for it in self.items if ERROR in (it.left, it.right)]


def _same(e: Optional[Entry], rec: dict, side: str) -> bool:
    return (e is not None and not e.is_dir and not e.is_link and e.size == rec.get("size")
            and abs(e.mtime - rec.get(side, -1.0)) < 1e-6)


def scrub(lfs, rfs, left: dict, right: dict, base: dict,
          cancel: Optional[Callable[[], bool]] = None,
          progress: Optional[Callable[[str, int], None]] = None) -> ScrubReport:
    report = ScrubReport()
    for rel in sorted(base):
        rec = base[rel]
        if rec.get("is_dir"):
            continue
        le, re_ = left.get(rel), right.get(rel)
        if not rec.get("sha"):
            report.items.append(ScrubItem(rel, UNKNOWN, UNKNOWN, le, re_))
            continue
        item = ScrubItem(rel, "", "", le, re_, sha=rec["sha"])
        for side, fs, e, key in (("left", lfs, le, "lm"), ("right", rfs, re_, "rm")):
            if cancel and cancel():
                report.cancelled = True
                return report
            if e is None:
                state = MISSING
            elif not _same(e, rec, key):
                state = CHANGED
            else:
                cb = (lambda n, r=rel: progress(r, n)) if progress else None
                try:
                    digest, size = fs.hash_file(rel, uncached=True, progress=cb, cancel=cancel)
                except Cancelled:
                    report.cancelled = True
                    return report
                except OSError as exc:
                    item.error = str(exc)
                    state = ERROR
                else:
                    report.checked_files += 1
                    report.checked_bytes += size
                    state = OK if digest == rec["sha"] else CORRUPT
            setattr(item, side, state)
        report.items.append(item)
    return report
