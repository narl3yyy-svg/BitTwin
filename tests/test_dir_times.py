"""Folder modification times follow the source after a sync."""

import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_engine import Base, write  # noqa: E402

from bittwin.core import session  # noqa: E402
from bittwin.core.fs_local import LocalFS  # noqa: E402
from bittwin.core.model import Action, Direction, Options, SyncMode  # noqa: E402
from sftp_helpers import HAVE_SSH_KEYGEN, RemoteRig  # noqa: E402

T1, T2, T3 = 1_600_000_000, 1_610_000_000, 1_620_000_000


def mtime(root, rel):
    return os.stat(os.path.join(root, rel)).st_mtime


def set_dirs(root):
    os.utime(os.path.join(root, "a/b"), (T2, T2))
    os.utime(os.path.join(root, "a"), (T1, T1))
    os.utime(os.path.join(root, "empty"), (T3, T3))


class DirTimeTests(Base):
    def setUp(self):
        super().setUp()
        write(self.L, "a/b/c.txt", b"c", T2)
        write(self.L, "a/top.txt", b"t", T1)
        os.makedirs(os.path.join(self.L, "empty"))
        set_dirs(self.L)

    def test_mirror_sets_folder_times(self):
        _, s = self.run_sync(mode=SyncMode.MIRROR)
        self.assertEqual(s.failed, 0, s.errors)
        for rel, t in (("a", T1), ("a/b", T2), ("empty", T3)):
            self.assertAlmostEqual(mtime(self.R, rel), t, delta=1, msg=rel)
        items = session.compare(LocalFS(self.L), LocalFS(self.R), Options())
        self.assertEqual([i.rel for i in items if i.action != Action.NONE], [])

    def test_changed_contents_get_the_time_back(self):
        self.run_sync(mode=SyncMode.MIRROR)
        write(self.L, "a/b/new.txt", b"n", T2)
        os.remove(os.path.join(self.L, "a/top.txt"))
        set_dirs(self.L)
        self.run_sync(mode=SyncMode.MIRROR)
        self.assertAlmostEqual(mtime(self.R, "a/b"), T2, delta=1)
        self.assertAlmostEqual(mtime(self.R, "a"), T1, delta=1)

    def test_right_to_left(self):
        os.rename(self.L, self.L + ".x")
        os.rename(self.R, self.L)
        os.rename(self.L + ".x", self.R)
        _, s = self.run_sync(mode=SyncMode.MIRROR, direction=Direction.RIGHT_TO_LEFT)
        self.assertAlmostEqual(mtime(self.L, "a/b"), T2, delta=1)

    def test_two_way_sets_new_folders_only(self):
        os.makedirs(os.path.join(self.R, "a"))
        os.utime(os.path.join(self.R, "a"), (T3, T3))
        _, s = self.run_sync(mode=SyncMode.TWO_WAY)
        self.assertAlmostEqual(mtime(self.R, "a/b"), T2, delta=1)     # created here
        self.assertAlmostEqual(mtime(self.R, "empty"), T3, delta=1)

    def test_update_mode(self):
        self.run_sync(mode=SyncMode.UPDATE)
        self.assertAlmostEqual(mtime(self.R, "a"), T1, delta=1)


@unittest.skipUnless(HAVE_SSH_KEYGEN, "ssh-keygen not installed")
class SFTPDirTimeTests(unittest.TestCase):
    def test_folder_times_on_sftp(self):
        rig = RemoteRig()
        self.addCleanup(rig.close)
        write(rig.L, "a/b/c.txt", b"c", T2)
        os.makedirs(os.path.join(rig.L, "empty"))
        os.utime(os.path.join(rig.L, "a/b"), (T2, T2))
        os.utime(os.path.join(rig.L, "a"), (T1, T1))
        os.utime(os.path.join(rig.L, "empty"), (T3, T3))
        rfs, lfs = rig.open(), LocalFS(rig.L)
        s = session.synchronize(lfs, rfs, Options(), session.compare(lfs, rfs, Options()))
        self.assertEqual(s.failed, 0, s.errors)
        for rel, t in (("a", T1), ("a/b", T2), ("empty", T3)):
            self.assertEqual(int(mtime(rig.R, rel)), t, rel)


if __name__ == "__main__":
    unittest.main()
