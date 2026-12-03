"""Carry out a plan with verified, crash-safe copies.

Every file copy follows the same procedure:

1. Stream the source into a hidden temp file next to the destination while
   computing its SHA-256.
2. Flush and fsync the temp file so the data is physically on the device,
   then drop it from the page cache.
3. Read the temp file back from the device and hash it again. The two hashes
   must match bit for bit.
4. Optionally re-read the source (also bypassing the cache) to make sure the
   source itself read back consistently.
5. Only then is the old destination archived (or replaced) and the temp file
   atomically renamed into place. A half-written file never replaces a good one.
   The archive keeps the old version via a hard link (or, where the
   filesystem has none, a verified copy), so the destination path holds
   either the old or the new file at every moment, even across a crash.

If any check fails the temp file is discarded and the copy is retried.
"""

from __future__ import annotations

import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

from .fs_local import CHUNK, read_buffer
from .log import RunLog
from .model import (ARCHIVE_DIR, Action, Cancelled, Direction, Entry, LinkUnsupported,
                    Options, PlanItem, Summary, SyncError, SyncMode, UnsafePath,
                    VerificationError)


def _write_all(f, buf) -> None:
    view = memoryview(buf)
    while view:
        n = f.write(view)
        if n is None:          # paramiko returns None after writing everything
            return
        view = view[n:]


# Files below this size are copied by several workers at once when a side is
# remote: their cost is round trips, not bandwidth.
PARALLEL_BELOW = 1024 * 1024


def _parent(rel: str) -> str:
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


def _parents(rel: str):
    while "/" in rel:
        rel = rel.rsplit("/", 1)[0]
        yield rel


class Executor:
    def __init__(self, left_fs, right_fs, opts: Options, log: Optional[RunLog] = None,
                 cancel: Optional[Callable[[], bool]] = None,
                 progress: Optional[Callable[[dict], None]] = None):
        self.fs = {"L": left_fs, "R": right_fs}
        self.opts = opts
        self.log = log
        self.cancel = cancel or (lambda: False)
        self.progress = progress
        self.stamp = time.strftime("%Y-%m-%d_%H%M%S")
        self._dirs_ok: dict[str, set] = {"L": set(), "R": set()}
        self._work_done = 0
        self._work_total = 0
        self._started = 0.0
        self._last_emit = 0.0
        self._current = ""
        self._phase = ""
        self._lock = threading.RLock()       # counters, log, progress
        self._dir_lock = threading.Lock()    # parent-folder creation
        self._stop = threading.Event()       # a worker saw a cancel

    # ------------------------------------------------------------ progress
    def _emit(self, force: bool = False, **extra) -> None:
        if not self.progress:
            return
        now = time.monotonic()
        if not force and now - self._last_emit < 0.1:
            return
        self._last_emit = now
        elapsed = max(now - self._started, 1e-6)
        info = {"done": self._work_done, "total": self._work_total, "file": self._current,
                "phase": self._phase, "elapsed": elapsed,
                "rate": self._work_done / elapsed}
        info.update(extra)
        self.progress(info)

    def _tick(self, n: int) -> None:
        with self._lock:
            self._work_done += n
            self._emit()

    def _cancelled(self) -> bool:
        return self._stop.is_set() or self.cancel()

    def _check_cancel(self) -> None:
        if self._stop.is_set() or self.cancel():
            self._stop.set()
            raise Cancelled()

    def _log(self, *parts) -> None:
        if self.log:
            with self._lock:
                self.log.line(*parts)

    # --------------------------------------------------------------- main
    def run(self, items: list[PlanItem]) -> Summary:
        s = Summary()
        passes = 3 if self.opts.reverify_source else 2
        by_rel = {it.rel: it for it in items}
        self._moved_from: dict[str, PlanItem] = {}
        for it in items:
            # The old path of a detected move gets its original action back if
            # the move itself was overridden (e.g. "copy instead").
            if it.moved_to and it.action == Action.NONE:
                partner = by_rel.get(it.moved_to)
                if partner is None or not partner.is_move or partner.move_from != it.rel:
                    it.action = it.alt_action
                else:
                    self._moved_from[it.rel] = it
        work = [it for it in items if it.action not in (Action.NONE, Action.SKIP)]
        self._work_total = sum(it.copy_bytes for it in work) * passes + len(work)
        self._started = time.monotonic()

        mkdirs = sorted((it for it in work if it.action in (Action.MKDIR_LEFT, Action.MKDIR_RIGHT)),
                        key=lambda it: it.rel.count("/"))
        copies = [it for it in work if it.is_move] + [it for it in work if it.is_copy]
        file_deletes = [it for it in work if it.is_delete and not it.is_dir]
        dir_deletes = sorted((it for it in work if it.is_delete and it.is_dir),
                             key=lambda it: it.rel.count("/"), reverse=True)
        s.skipped = sum(1 for it in items if it.action == Action.SKIP)

        try:
            for group, fn in ((mkdirs, self._do_mkdir), (copies, self._do_transfer),
                              (file_deletes, self._do_delete), (dir_deletes, self._do_rmdir)):
                if fn == self._do_transfer and self._workers() > 1:
                    small = [it for it in group if it.is_copy and it.copy_bytes < PARALLEL_BELOW]
                    rest = [it for it in group if not (it.is_copy
                                                       and it.copy_bytes < PARALLEL_BELOW)]
                    for it in rest:
                        self._one(it, s, fn)
                    self._parallel(small, s, fn)
                    continue
                for it in group:
                    self._one(it, s, fn)
            self._phase = "Setting folder dates"
            self._fix_dir_times(items)
        except Cancelled:
            s.cancelled = True
            self._log("CANCELLED", "by user")
        self._emit(force=True)
        return s

    def _fix_dir_times(self, items: list[PlanItem]) -> None:
        """Give target folders the source folders' modification times, once
        every file is in place (writing into a folder changes its time), the
        deepest folders first. Folder times are never compared, so this can't
        make folders show up as different. Two-way: only folders created by
        this run (an existing folder pair has no "source" side). Only folders
        whose content changed or whose time differs are touched."""
        touched = {"L": set(), "R": set()}
        for it in items:
            if not it.done or it.error or it.action in (Action.NONE, Action.SKIP):
                continue
            _, dst = self._sides(it.action)
            for rel in (it.rel, it.move_from):
                if rel:
                    touched[dst].update(_parents(rel))
            if it.is_dir:
                touched[dst].add(it.rel)
        if self.opts.mode == SyncMode.TWO_WAY:
            todo = [(it, *self._sides(it.action)) for it in items
                    if it.action in (Action.MKDIR_LEFT, Action.MKDIR_RIGHT) and it.done]
        else:
            src, dst = ("L", "R") if self.opts.direction == Direction.LEFT_TO_RIGHT else ("R", "L")
            mk = Action.MKDIR_RIGHT if dst == "R" else Action.MKDIR_LEFT
            todo = [(it, src, dst) for it in items if it.is_dir and not it.error
                    and it.action in (Action.NONE, mk)]
        todo.sort(key=lambda t: t[0].rel.count("/"), reverse=True)
        for it, src, dst in todo:
            src_e = it.left if src == "L" else it.right
            dst_e = it.right if dst == "R" else it.left
            if src_e is None or not src_e.is_dir or src_e.is_link:
                continue
            if (it.rel not in touched[dst] and dst_e is not None and dst_e.is_dir
                    and abs(dst_e.mtime - src_e.mtime) <= 1.0):
                continue
            self._check_cancel()
            try:
                self.fs[dst].set_dir_mtime(it.rel, src_e.mtime)
            except Exception as exc:  # folder times are cosmetic: log, don't fail
                self._log("NOTE", dst, it.rel, f"folder time not set: {exc}")

    def _one(self, it: PlanItem, s: Summary, fn) -> None:
        self._check_cancel()
        self._current = it.rel
        try:
            if it.action in it.blocked:
                raise SyncError(it.note or "This action is not allowed for this item")
            fn(it, s)
            it.done = True
        except Cancelled:
            raise
        except Exception as exc:  # record and continue with the next file
            it.error = str(exc) or exc.__class__.__name__
            with self._lock:
                s.failed += 1
                s.errors.append((it.rel, it.error))
            self._log("FAILED", it.action.value, it.rel, it.error)
        self._tick(1)

    def _workers(self) -> int:
        remote = any(getattr(fs, "kind", "") == "sftp" for fs in self.fs.values())
        if not remote:
            return 1
        n = max(1, int(self.opts.parallel))
        if self.opts.server_hash:
            n = min(n, 4)  # each worker may also open an exec channel (MaxSessions 10)
        return n

    def _parallel(self, items: list[PlanItem], s: Summary, fn) -> None:
        """Copy small files with several workers, each on its own SFTP
        channel. Cancel stops every worker within its current file."""
        n = min(self._workers(), len(items))
        sides = [fs for fs in self.fs.values() if hasattr(fs, "prepare_workers")]
        for fs in sides:
            n = min(n, fs.prepare_workers(n))
        if n < 2:
            for it in items:
                self._one(it, s, fn)
            return

        def init():
            for fs in sides:
                fs.open_worker_channel()

        def work(it):
            try:
                self._one(it, s, fn)
            except Cancelled:
                self._stop.set()

        try:
            with ThreadPoolExecutor(max_workers=n, initializer=init) as pool:
                list(pool.map(work, items))
        finally:
            for fs in sides:
                fs.release_all_workers()
        if self._stop.is_set():
            raise Cancelled()

    # ------------------------------------------------------------- helpers
    def _sides(self, action: Action) -> tuple[str, str]:
        if action in (Action.COPY_LTR, Action.MKDIR_RIGHT, Action.DELETE_RIGHT,
                      Action.MOVE_RIGHT):
            return "L", "R"
        return "R", "L"

    def _ensure_parent(self, side: str, rel: str) -> None:
        parent = _parent(rel)
        if not parent or parent in self._dirs_ok[side]:
            return
        with self._dir_lock:
            self._ensure_parent_locked(side, parent)

    def _ensure_parent_locked(self, side: str, parent: str) -> None:
        if parent in self._dirs_ok[side]:
            return
        fs = self.fs[side]
        st = fs.stat(parent)
        if st is not None and st.is_link:
            raise UnsafePath(f"Destination folder '{parent}' is a symbolic link - skipped for safety")
        if st is not None and not st.is_dir:
            self._discard(side, parent)
            st = None
        if st is None:
            fs.mkdir(parent)
        self._dirs_ok[side].add(parent)

    def _archive_rel(self, rel: str) -> str:
        return f"{ARCHIVE_DIR}/{self.stamp}/{rel}"

    def _discard(self, side: str, rel: str) -> None:
        """Remove whatever is at rel (file or folder), archiving if enabled."""
        fs = self.fs[side]
        st = fs.stat(rel)
        if st is None:
            return
        if self.opts.archive:
            fs.move(rel, self._archive_rel(rel))
            self._log("ARCHIVED", side, rel, "->", self._archive_rel(rel))
        elif st.is_dir:
            self._remove_tree(fs, rel)
        else:
            fs.remove(rel)

    def _keep_in_archive(self, side: str, rel: str) -> None:
        """Put the current file at rel into the archive while leaving rel in
        place, so the atomic rename that follows never leaves rel missing.

        Order of preference: hard link (instant, no extra space); verified copy
        (FAT/exFAT/NTFS, SFTP servers without hardlink@openssh.com); and as a
        last resort, when even the copy fails (e.g. no space for it), the old
        move-then-rename, which has a short window without a file at rel."""
        fs = self.fs[side]
        arch = self._archive_rel(rel)
        if fs.stat(arch) is not None:
            return  # archived by an earlier attempt of this run; rel is unchanged
        try:
            fs.link(rel, arch)
            how = "hard link"
        except LinkUnsupported:
            try:
                self._copy_within(fs, rel, arch)
                how = "verified copy"
            except Cancelled:
                raise
            except Exception as exc:
                fs.move(rel, arch)
                how = f"moved - archive copy failed: {exc}"
        self._log("ARCHIVED", side, rel, "->", arch, f"({how})")

    def _copy_within(self, fs, rel: str, dst_rel: str) -> None:
        """Verified copy of a file to another path on the same side."""
        st = fs.stat(rel)
        if st is None or st.is_dir or st.is_link:
            raise SyncError(f"Cannot copy '{rel}' into the archive")
        parent = _parent(dst_rel)
        if parent:
            fs.mkdir(parent)
        tmp, out = fs.create_temp(dst_rel)
        ok = False
        try:
            h = hashlib.sha256()
            try:
                with fs.open_read(rel) as inp:
                    while True:
                        self._check_cancel()
                        buf = inp.read(CHUNK)
                        if not buf:
                            break
                        h.update(buf)
                        _write_all(out, buf)
            finally:
                fs.finish_temp(out)
            again, _ = fs.hash_file(tmp, uncached=True, cancel=self.cancel)
            if again != h.hexdigest():
                raise VerificationError("Archive copy did not read back identically")
            fs.set_attrs(tmp, st.mtime, st.mode)
            fs.replace(tmp, dst_rel)
            ok = True
        finally:
            if not ok:
                fs.remove_temp(tmp)

    def _remove_tree(self, fs, rel: str) -> None:
        entries = fs.scan([], start=rel)
        for e in sorted(entries.values(), key=lambda e: e.rel.count("/"), reverse=True):
            if e.is_dir:
                fs.rmdir(e.rel)
            else:
                fs.remove(e.rel)
        fs.rmdir(rel)

    # ---------------------------------------------------------- operations
    def _do_mkdir(self, it: PlanItem, s: Summary) -> None:
        _, dst = self._sides(it.action)
        fs = self.fs[dst]
        self._phase = "Creating folder"
        st = fs.stat(it.rel)
        if st is not None and not st.is_dir:
            self._discard(dst, it.rel)
            st = None
        if st is None:
            self._ensure_parent(dst, it.rel)
            fs.mkdir(it.rel)
            s.dirs_created += 1
            self._log("MKDIR", dst, it.rel)
        self._dirs_ok[dst].add(it.rel)
        after = fs.stat(it.rel)
        if dst == "R":
            it.right_after, it.left_after = after, it.left
        else:
            it.left_after, it.right_after = after, it.right

    def _do_delete(self, it: PlanItem, s: Summary) -> None:
        _, dst = self._sides(it.action)
        self._phase = "Archiving" if self.opts.archive else "Deleting"
        st = self.fs[dst].stat(it.rel)
        if st is None:
            return  # already gone (e.g. removed together with its folder)
        self._discard(dst, it.rel)
        s.deleted += 1
        self._log("DELETED" if not self.opts.archive else "REMOVED", dst, it.rel)

    def _do_rmdir(self, it: PlanItem, s: Summary) -> None:
        _, dst = self._sides(it.action)
        fs = self.fs[dst]
        st = fs.stat(it.rel)
        if st is None:
            return
        if not st.is_dir:
            self._discard(dst, it.rel)
            s.deleted += 1
            return
        if fs.rmdir(it.rel):
            s.deleted += 1
            self._log("RMDIR", dst, it.rel)
        else:
            it.note = "Folder kept - it still contains excluded or skipped items"
            self._log("KEPT", dst, it.rel, "(not empty)")

    def _do_transfer(self, it: PlanItem, s: Summary) -> None:
        if it.is_move:
            self._do_move(it, s)
        else:
            self._do_copy(it, s)

    def _do_move(self, it: PlanItem, s: Summary) -> None:
        """Rename the old copy on the destination side to the new path, after
        checking it still has exactly the content of the moved source file.
        Otherwise fall back to a normal verified copy (and remove the old path
        as the plan intended)."""
        src, dst = self._sides(it.action)
        fs = self.fs[dst]
        entry: Entry = it.left if src == "L" else it.right
        old = it.move_from
        self._phase = "Checking moved file"
        st = fs.stat(old)
        ok = (st is not None and not st.is_dir and not st.is_link and st.size == entry.size
              and fs.stat(it.rel) is None)
        if ok:
            digest, _ = fs.hash_file(old, uncached=True, progress=self._tick, cancel=self.cancel)
            ok = digest == it.move_hash
        if not ok:
            self._log("MOVE-FALLBACK", dst, old, "->", it.rel, "(content changed - copying)")
            it.action = Action.COPY_LTR if src == "L" else Action.COPY_RTL
            it.note = "The old copy no longer matched - copied instead of moved"
            self._do_copy(it, s)
            partner = self._moved_from.get(old)
            if partner is not None and partner.alt_action != Action.NONE:
                if fs.stat(old) is not None:
                    self._discard(dst, old)
                    s.deleted += 1
                partner.action = partner.alt_action
                partner.done = True
            return
        self._phase = "Moving"
        self._ensure_parent(dst, it.rel)
        fs.move(old, it.rel)
        fs.set_attrs(it.rel, entry.mtime, entry.mode)
        final = fs.stat(it.rel)
        if final is None or final.size != entry.size:
            raise SyncError("File missing or wrong size after the move")
        it.digest = it.move_hash
        if dst == "R":
            it.left_after, it.right_after = entry, final
        else:
            it.left_after, it.right_after = final, entry
        s.moved += 1
        partner = self._moved_from.get(old)
        if partner is not None:
            partner.done = True
        self._log("MOVED", dst, old, "->", it.rel, f"sha256={it.move_hash}", "VERIFIED")

    def _do_copy(self, it: PlanItem, s: Summary) -> None:
        src, dst = self._sides(it.action)
        entry: Entry = it.left if src == "L" else it.right
        last_error: Optional[Exception] = None
        for attempt in range(self.opts.retries + 1):
            self._check_cancel()
            try:
                had = it.right if dst == "R" else it.left
                digest, final = self._copy_once(src, dst, entry, it.rel,
                                                expect_new=had is None)
                it.digest = digest
                if dst == "R":
                    it.left_after, it.right_after = entry, final
                else:
                    it.left_after, it.right_after = final, entry
                with self._lock:
                    s.copied += 1
                    s.verified += 1
                    s.copied_bytes += entry.size
                self._log("COPIED", f"{src}->{dst}", it.rel, f"{entry.size} bytes",
                          f"sha256={digest}", "VERIFIED")
                return
            except VerificationError as exc:
                last_error = exc
                self._log("RETRY", it.rel, f"attempt {attempt + 1}:", str(exc))
        raise last_error or SyncError("copy failed")

    def _copy_once(self, src: str, dst: str, entry: Entry,
                   dst_rel: Optional[str] = None, expect_new: bool = False) -> tuple[str, Entry]:
        """Copy entry to dst_rel on the other side. The two names differ only
        when a case-insensitive side spells it differently ('A.txt' vs 'a.txt').
        expect_new: the comparison found nothing at the destination, so the
        copy is renamed into place with a rename that never overwrites; if
        something appeared there meanwhile, the normal archive-and-replace
        path is used instead."""
        sfs, dfs = self.fs[src], self.fs[dst]
        src_rel = entry.rel
        rel = dst_rel or src_rel
        before = sfs.stat(src_rel)
        if before is None:
            raise SyncError("Source file no longer exists - compare again")
        if before.is_link:
            raise UnsafePath("Source is now a symbolic link - skipped for safety")
        if before.is_dir or before.size != entry.size or abs(before.mtime - entry.mtime) > 1e-3:
            raise SyncError("Source file changed since the comparison - compare again")

        self._ensure_parent(dst, rel)
        tmp, out = dfs.create_temp(rel)
        ok = False
        try:
            # 1. copy + hash
            self._phase = "Copying"
            h = hashlib.sha256()
            written = 0
            try:
                short_eof = getattr(sfs, "short_read_is_eof", False)
                # Local to local: read into one reused buffer (the file object
                # writes it out synchronously before the next read).
                reuse = sfs.kind == "local" and dfs.kind == "local"
                rbuf = read_buffer() if reuse else None
                rview = memoryview(rbuf) if reuse else None
                with sfs.open_read(src_rel, entry.size) as inp:
                    while True:
                        self._check_cancel()
                        if reuse:
                            n = inp.readinto(rbuf)
                            buf = rview[:n]
                        else:
                            buf = inp.read(CHUNK)
                            n = len(buf)
                        if not n:
                            break
                        h.update(buf)
                        _write_all(out, buf)
                        written += n
                        self._tick(n)
                        if short_eof and n < CHUNK:
                            break
            finally:
                # 2. flush + fsync to the device
                dfs.finish_temp(out)
            src_digest = h.hexdigest()

            after = sfs.stat(src_rel)
            if after is None or after.size != before.size or after.mtime != before.mtime \
                    or written != before.size:
                raise VerificationError("Source changed while it was being copied")

            # 3. read the copy back from the device
            self._phase = "Verifying copy"
            dst_digest, dst_size = dfs.hash_file(tmp, uncached=True, progress=self._tick,
                                                 cancel=self._cancelled, size=written)
            if dst_size != written or dst_digest != src_digest:
                raise VerificationError(
                    f"Verification failed: copy hashes {dst_digest[:16]}..., "
                    f"source {src_digest[:16]}...")

            # 4. re-read the source
            if self.opts.reverify_source:
                self._phase = "Re-checking source"
                again, _ = sfs.hash_file(src_rel, uncached=True, progress=self._tick,
                                         cancel=self._cancelled, size=entry.size)
                if again != src_digest:
                    raise VerificationError("Source returned different data on a second read "
                                            "(failing drive or cable?)")

            # 5. attributes, archive old version, atomic rename
            dfs.set_attrs(tmp, entry.mtime, entry.mode)
            if expect_new:
                try:
                    dfs.replace_new(tmp, rel)
                    ok = True
                except FileExistsError:
                    self._log("NOTE", dst, rel, "appeared since the comparison")
            if not ok:
                existing = dfs.stat(rel)
                if existing is not None and existing.is_dir:
                    self._discard(dst, rel)          # a folder cannot be replaced atomically
                elif existing is not None and self.opts.archive:
                    self._keep_in_archive(dst, rel)  # rel stays in place
                dfs.replace(tmp, rel)
                ok = True
        finally:
            if not ok:
                dfs.remove_temp(tmp)

        final = dfs.entry_after_replace(rel, written, entry.mtime, entry.mode) or dfs.stat(rel)
        if final is None or final.size != entry.size:
            raise SyncError("File missing or wrong size after rename")
        return src_digest, final
