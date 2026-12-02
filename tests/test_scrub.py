"""Hashes in the sync history (format v2) and the bit-rot Scrub."""

import hashlib
import json
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_engine import Base, readb, write  # noqa: E402
from test_engine import archived_files  # noqa: E402

from bittwin.core import baseline, scrub, session  # noqa: E402
from bittwin.core.fs_local import LocalFS  # noqa: E402
from bittwin.core.model import CompareMethod, Direction, Options, SyncMode  # noqa: E402


def sha(b):
    return hashlib.sha256(b).hexdigest()


def rot(path):
    """Flip one bit without changing size or modification time."""
    st = os.stat(path)
    with open(path, "r+b") as f:
        f.seek(st.st_size // 2)
        b = f.read(1)
        f.seek(st.st_size // 2)
        f.write(bytes([b[0] ^ 0x01]))
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


class HistoryHashTests(Base):
    def history(self):
        return baseline.load_for(LocalFS(self.L), LocalFS(self.R))

    def test_every_mode_records_verified_hashes(self):
        for mode in (SyncMode.MIRROR, SyncMode.UPDATE, SyncMode.TWO_WAY):
            with self.subTest(mode=mode):
                name = f"{mode.value}.txt"
                write(self.L, name, mode.value.encode(), time.time() - 100)
                _, s = self.run_sync(mode=mode)
                self.assertEqual(s.failed, 0, s.errors)
                rec = self.history()[name]
                self.assertEqual(rec["sha"], sha(mode.value.encode()))
                self.assertAlmostEqual(rec["vt"], time.time(), delta=60)

    def test_size_and_date_compare_keeps_hashes(self):
        write(self.L, "a.txt", b"abc", time.time() - 100)
        self.run_sync()
        before = self.history()["a.txt"]
        self.run_sync()  # nothing to do, time+size compare
        self.assertEqual(self.history()["a.txt"]["sha"], before["sha"])

    def test_hash_dropped_when_file_changed(self):
        write(self.L, "a.txt", b"abc", time.time() - 100)
        self.run_sync()
        # edit both sides identically outside BitTwin
        for root in (self.L, self.R):
            write(root, "a.txt", b"xyz", time.time() - 50)
        self.run_sync()
        self.assertNotIn("sha", self.history()["a.txt"])

    def test_content_compare_records_hashes(self):
        for root in (self.L, self.R):
            write(root, "same.bin", b"identical", 1_600_000_000)
        session.compare(LocalFS(self.L), LocalFS(self.R), Options(compare=CompareMethod.CONTENT))
        self.assertEqual(self.history()["same.bin"]["sha"], sha(b"identical"))

    def test_version_1_history_is_read(self):
        write(self.L, "old.txt", b"v1", 1_600_000_000)
        write(self.R, "old.txt", b"v1", 1_600_000_000)
        lfs, rfs = LocalFS(self.L), LocalFS(self.R)
        rec = {"is_dir": False, "size": 2, "lm": 1_600_000_000.0, "rm": 1_600_000_000.0}
        path = baseline._path(baseline.identity(lfs), baseline.identity(rfs))
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "left": baseline.identity(lfs),
                       "right": baseline.identity(rfs),
                       "entries": {"old.txt": rec}}, f)
        self.assertEqual(baseline.load_for(lfs, rfs), {"old.txt": rec})
        report = session.scrub(lfs, rfs, Options())
        self.assertEqual([(i.rel, i.left, i.right) for i in report.items],
                         [("old.txt", scrub.UNKNOWN, scrub.UNKNOWN)])
        # a two-way sync still treats it as known history
        items, s = self.run_sync(mode=SyncMode.TWO_WAY)
        self.assertEqual(s.failed, 0)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["version"], 2)


class ScrubTests(Base):
    def setUp(self):
        super().setUp()
        old = time.time() - 3600
        write(self.L, "docs/a.txt", b"alpha " * 1000, old)
        write(self.L, "b.bin", os.urandom(200_000), old)
        write(self.L, "c.txt", b"gamma", old)
        _, s = self.run_sync()
        self.assertEqual(s.failed, 0)
        self.lfs, self.rfs = LocalFS(self.L), LocalFS(self.R)

    def scrub(self):
        return session.scrub(self.lfs, self.rfs, Options())

    def test_clean(self):
        r = self.scrub()
        self.assertEqual(r.ok, 3)
        self.assertEqual(r.corrupted, [])
        self.assertEqual(r.checked_files, 6)

    def test_corruption_on_right_is_found_and_repaired(self):
        bad = os.path.join(self.R, "b.bin")
        good = readb(os.path.join(self.L, "b.bin"))
        rot(bad)
        r = self.scrub()
        self.assertEqual([i.rel for i in r.corrupt_right], ["b.bin"])
        self.assertEqual(r.corrupt_left, [])
        self.assertEqual(r.corrupted[0].repairable, "ltr")
        items, s = session.repair(self.lfs, self.rfs, Options(archive=False), r)
        self.assertEqual(s.failed, 0, s.errors)
        self.assertEqual(readb(bad), good)
        arch = archived_files(self.R)  # corrupted copy archived even with archive off
        self.assertEqual(len(arch), 1)
        self.assertNotEqual(readb(arch[0]), good)
        again = self.scrub()
        self.assertEqual((again.ok, again.corrupted), (3, []))

    def test_corruption_on_left_is_repaired_from_right(self):
        rot(os.path.join(self.L, "docs/a.txt"))
        r = self.scrub()
        self.assertEqual([i.rel for i in r.corrupt_left], ["docs/a.txt"])
        _, s = session.repair(self.lfs, self.rfs, Options(), r)
        self.assertEqual(s.failed, 0, s.errors)
        self.assertEqual(readb(os.path.join(self.L, "docs/a.txt")), b"alpha " * 1000)

    def test_both_sides_corrupt_is_not_repairable(self):
        rot(os.path.join(self.L, "c.txt"))
        rot(os.path.join(self.R, "c.txt"))
        r = self.scrub()
        self.assertEqual(r.corrupted[0].repairable, "")
        self.assertEqual(session.repair_plan(r), [])

    def test_edited_file_is_not_corruption(self):
        write(self.L, "c.txt", b"GAMMA", time.time())
        r = self.scrub()
        it = [i for i in r.items if i.rel == "c.txt"][0]
        self.assertEqual((it.left, it.right), (scrub.CHANGED, scrub.OK))
        self.assertEqual(r.corrupted, [])

    def test_repair_keeps_other_history(self):
        rot(os.path.join(self.R, "c.txt"))
        session.repair(self.lfs, self.rfs, Options(), self.scrub())
        hist = baseline.load_for(self.lfs, self.rfs)
        self.assertEqual(sorted(k for k, v in hist.items() if v.get("sha")),
                         ["b.bin", "c.txt", "docs/a.txt"])

    def test_scrub_with_swapped_sides(self):
        rot(os.path.join(self.R, "c.txt"))
        r = session.scrub(self.rfs, self.lfs, Options(direction=Direction.RIGHT_TO_LEFT))
        self.assertEqual([i.rel for i in r.corrupt_left], ["c.txt"])


if __name__ == "__main__":
    unittest.main()
