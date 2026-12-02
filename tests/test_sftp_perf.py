"""SFTP speed-ups must not cost any safety: round-trip budget, parallel
small-file copies on separate channels, no-overwrite renames."""

import os
import sys
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_engine import archived_files, readb, sha, write  # noqa: E402

from paramiko.sftp import CMD_SETSTAT, SFTP_PERMISSION_DENIED  # noqa: E402

from bittwin.core import session  # noqa: E402
from bittwin.core.fs_local import LocalFS  # noqa: E402
from bittwin.core.model import TEMP_SUFFIX, Options, SyncMode  # noqa: E402
from sftp_helpers import HAVE_SSH_KEYGEN, RemoteRig  # noqa: E402
from sftp_server import _ExtSFTPServer, _SFTP  # noqa: E402

COUNT = {"n": 0}
COUNT_LOCK = threading.Lock()


class _Counting(_SFTP):
    pass


_orig_process = _ExtSFTPServer._process


def _counting_process(self, t, request_number, msg):
    if getattr(self.server, "COUNT", False):
        with COUNT_LOCK:
            COUNT["n"] += 1
    return _orig_process(self, t, request_number, msg)


_ExtSFTPServer._process = _counting_process
_Counting.COUNT = True


class _NoPermissions(_SFTP):
    """setstat with permissions fails (like some NAS / FAT-backed servers)."""

    def chattr(self, path, attr):
        if attr._flags & attr.FLAG_PERMISSIONS:
            return SFTP_PERMISSION_DENIED
        return super().chattr(path, attr)


@unittest.skipUnless(HAVE_SSH_KEYGEN, "ssh-keygen not installed")
class SFTPPerfTests(unittest.TestCase):
    def rig(self, cls=_SFTP):
        rig = RemoteRig(cls)
        self.addCleanup(rig.close)
        return rig

    def test_round_trip_budget_for_a_new_file(self):
        def count(n):
            rig = self.rig(_Counting)
            for i in range(n):
                write(rig.L, f"d/a{i}.bin", os.urandom(5000), time.time() - 100)
            os.makedirs(os.path.join(rig.R, "d"))
            rfs, lfs = rig.open(), LocalFS(rig.L)
            opts = Options(reverify_source=False, parallel=1)
            items = session.compare(lfs, rfs, opts)
            COUNT["n"] = 0
            s = session.synchronize(lfs, rfs, opts, items)
            self.assertEqual(s.failed, 0, s.errors)
            return COUNT["n"]
        one, six = count(1), count(6)
        # Per file: open, write + fsync (pipelined), close, open, read, read
        # (EOF), close, setstat, rename = 10. BitTwin 1.2 sent 16 per file.
        self.assertLessEqual((six - one) / 5, 10, (one, six))
        # Per folder: 2 lstats (parent checks) + lstat + utime for its date.
        self.assertLessEqual(one - 10, 4, one)

    def test_parallel_small_files(self):
        rig = self.rig()
        old = time.time() - 100
        for i in range(120):
            write(rig.L, f"d{i % 7}/f{i:03d}.bin", os.urandom(1000 + i), old)
        write(rig.L, "big.bin", os.urandom(3 * 1024 * 1024), old)
        rfs, lfs = rig.open(), LocalFS(rig.L)
        opts = Options(mode=SyncMode.MIRROR, parallel=6)
        s = session.synchronize(lfs, rfs, opts, session.compare(lfs, rfs, opts))
        self.assertEqual((s.failed, s.copied, s.verified), (0, 121, 121), s.errors)
        for dp, _, fs in os.walk(rig.L):
            for f in fs:
                p = os.path.join(dp, f)
                self.assertEqual(sha(p), sha(os.path.join(rig.R, os.path.relpath(p, rig.L))))
        self.assertGreater(len(rfs._channels), 1)  # really used several channels
        again = session.compare(lfs, rfs, opts)
        self.assertEqual([i.rel for i in again if i.action.value != "none"], [])

    def test_server_session_limit(self):
        for limit, expect in ((1, 0), (3, 2)):
            with self.subTest(limit=limit):
                rig = RemoteRig(max_sessions=limit)
                self.addCleanup(rig.close)
                for i in range(40):
                    write(rig.L, f"f{i:02d}.bin", os.urandom(500), time.time() - 100)
                rfs, lfs = rig.open(), LocalFS(rig.L)
                opts = Options(parallel=6)
                s = session.synchronize(lfs, rfs, opts, session.compare(lfs, rfs, opts))
                self.assertEqual((s.failed, s.copied), (0, 40), s.errors)
                self.assertEqual(len(rfs._channels), expect)

    def test_parallel_cancel_leaves_only_complete_files(self):
        rig = self.rig()
        for i in range(200):
            write(rig.L, f"f{i:03d}.bin", os.urandom(2000), time.time() - 100)
        rfs, lfs = rig.open(), LocalFS(rig.L)
        opts = Options(parallel=6)
        items = session.compare(lfs, rfs, opts)
        n = {"c": 0}
        lock = threading.Lock()

        def cancel():
            with lock:
                n["c"] += 1
                return n["c"] > 150

        s = session.synchronize(lfs, rfs, opts, items, cancel=cancel)
        self.assertTrue(s.cancelled)
        names = os.listdir(rig.R)
        self.assertFalse([f for f in names if f.endswith(TEMP_SUFFIX)])
        self.assertLess(len(names), 200)
        for f in names:
            self.assertEqual(sha(os.path.join(rig.L, f)), sha(os.path.join(rig.R, f)))

    def test_file_appearing_after_compare_is_archived_not_overwritten(self):
        rig = self.rig()
        write(rig.L, "new.txt", b"from left", time.time() - 100)
        rfs, lfs = rig.open(), LocalFS(rig.L)
        opts = Options(mode=SyncMode.MIRROR, archive=True)
        items = session.compare(lfs, rfs, opts)
        write(rig.R, "new.txt", b"someone else's file")  # appears meanwhile
        s = session.synchronize(lfs, rfs, opts, items)
        self.assertEqual(s.failed, 0, s.errors)
        self.assertEqual(readb(os.path.join(rig.R, "new.txt")), b"from left")
        self.assertEqual([readb(p) for p in archived_files(rig.R)], [b"someone else's file"])

    def test_local_file_appearing_after_compare(self):
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        L, R = os.path.join(tmp, "L"), os.path.join(tmp, "R")
        write(L, "new.txt", b"from left", time.time() - 100)
        os.makedirs(R)
        lfs, rfs = LocalFS(L), LocalFS(R)
        opts = Options(mode=SyncMode.MIRROR, archive=True)
        items = session.compare(lfs, rfs, opts)
        write(R, "new.txt", b"someone else's file")
        session.synchronize(lfs, rfs, opts, items)
        self.assertEqual([readb(p) for p in archived_files(R)], [b"someone else's file"])

    def test_planted_temp_symlink_is_not_followed(self):
        rig = self.rig()
        outside = os.path.join(rig.tmp, "outside.txt")
        write(rig.tmp, "outside.txt", b"do not touch")
        os.symlink(outside, os.path.join(rig.R, ".doc.txt" + TEMP_SUFFIX))
        write(rig.L, "doc.txt", b"payload", time.time() - 100)
        rfs, lfs = rig.open(), LocalFS(rig.L)
        s = session.synchronize(lfs, rfs, Options(), session.compare(lfs, rfs, Options()))
        self.assertEqual(s.failed, 0, s.errors)
        self.assertEqual(readb(outside), b"do not touch")
        self.assertEqual(readb(os.path.join(rig.R, "doc.txt")), b"payload")

    def test_server_refusing_permissions_still_gets_mtime(self):
        rig = self.rig(_NoPermissions)
        t = time.time() - 5000
        write(rig.L, "a.txt", b"abc", t)
        rfs, lfs = rig.open(), LocalFS(rig.L)
        s = session.synchronize(lfs, rfs, Options(), session.compare(lfs, rfs, Options()))
        self.assertEqual(s.failed, 0, s.errors)
        self.assertEqual(int(os.stat(os.path.join(rig.R, "a.txt")).st_mtime), int(t))
        self.assertTrue(CMD_SETSTAT)



@unittest.skipUnless(HAVE_SSH_KEYGEN, "ssh-keygen not installed")
class ServerHashTests(unittest.TestCase):
    NAME = "it's a $(test) & `file`.bin"   # quoting must hold

    def run_upload(self, exec_mode, server_hash=True):
        rig = RemoteRig(exec_mode=exec_mode)
        self.addCleanup(rig.close)
        write(rig.L, self.NAME, os.urandom(70_000), time.time() - 100)
        write(rig.L, "sub/b.txt", b"bee", time.time() - 100)
        rfs, lfs = rig.open(), LocalFS(rig.L)
        opts = Options(server_hash=server_hash, parallel=1)
        s = session.synchronize(lfs, rfs, opts, session.compare(lfs, rfs, opts))
        cmds = [c for h in rig.server.handlers for c in h.commands]
        return rig, rfs, s, cmds

    def test_direct_hash_used_for_verification(self):
        rig, rfs, s, cmds = self.run_upload("direct")
        self.assertEqual(s.failed, 0, s.errors)
        self.assertTrue(cmds and all(c.startswith("{ dd if=") for c in cmds), cmds)
        self.assertTrue(rfs._server_hash_ok)
        self.assertEqual(sha(os.path.join(rig.L, self.NAME)), sha(os.path.join(rig.R, self.NAME)))

    def test_falls_back_to_plain_sha256sum_without_o_direct(self):
        rig, rfs, s, cmds = self.run_upload("plain")
        self.assertEqual(s.failed, 0, s.errors)
        self.assertFalse(rfs._direct_ok)
        self.assertTrue(cmds[-1].startswith("sha256sum -- "))

    def test_falls_back_to_read_back_without_shell(self):
        for mode in (None, "nosha"):
            with self.subTest(mode=mode):
                rig, rfs, s, cmds = self.run_upload(mode)
                self.assertEqual(s.failed, 0, s.errors)
                self.assertFalse(rfs._server_hash_ok)

    def test_off_by_default(self):
        rig, rfs, s, cmds = self.run_upload("direct", server_hash=False)
        self.assertEqual(cmds, [])

    def test_wrong_server_hash_never_replaces_the_file(self):
        rig = RemoteRig(exec_mode="lie")
        self.addCleanup(rig.close)
        write(rig.L, "doc.txt", b"new", time.time())
        write(rig.R, "doc.txt", b"old", time.time() - 999)
        rfs, lfs = rig.open(), LocalFS(rig.L)
        opts = Options(server_hash=True)
        s = session.synchronize(lfs, rfs, opts, session.compare(lfs, rfs, opts))
        self.assertEqual(s.failed, 1)
        self.assertEqual(readb(os.path.join(rig.R, "doc.txt")), b"old")


if __name__ == "__main__":
    unittest.main()
