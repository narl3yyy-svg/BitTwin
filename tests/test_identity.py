"""Sync history follows the drive (filesystem UUID), not its mount path."""

import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_engine import write  # noqa: E402

from bittwin.core import baseline, identity, session  # noqa: E402
from bittwin.core.fs_local import LocalFS  # noqa: E402
from bittwin.core.model import Action, Options, SyncMode  # noqa: E402


def mountinfo(mnt, root="/", fstype="exfat", source="/dev/sdb1"):
    esc = mnt.replace(" ", "\\040")
    return (f"22 1 259:2 / / rw - ext4 /dev/nvme0n1p2 rw\n"
            f"94 22 8:17 {root} {esc} rw,nosuid - {fstype} {source} rw\n")


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def ident(self, path, info):
        with mock.patch.object(identity, "_uuid_for", return_value="ABCD-1234"):
            return identity.local_identity(path, info)

    def test_same_drive_at_another_mount_point(self):
        for mnt in ("USB", "USB 1"):
            os.makedirs(os.path.join(self.tmp, mnt, "photos"))
        a = self.ident(os.path.join(self.tmp, "USB", "photos"),
                       mountinfo(os.path.join(self.tmp, "USB")))
        b = self.ident(os.path.join(self.tmp, "USB 1", "photos"),
                       mountinfo(os.path.join(self.tmp, "USB 1")))
        self.assertEqual(a, "uuid://ABCD-1234/photos")
        self.assertEqual(a, b)

    def test_mount_root_and_bind_mounts(self):
        os.makedirs(os.path.join(self.tmp, "m"))
        self.assertEqual(self.ident(os.path.join(self.tmp, "m"), mountinfo(
            os.path.join(self.tmp, "m"), root="/sub/dir")), "uuid://ABCD-1234/sub/dir")
        self.assertEqual(self.ident(os.path.join(self.tmp, "m"), mountinfo(
            os.path.join(self.tmp, "m"))), "uuid://ABCD-1234/")

    def test_no_uuid_falls_back_to_path(self):
        with mock.patch.object(identity, "_uuid_for", return_value=None):
            self.assertEqual(identity.local_identity(self.tmp, mountinfo(self.tmp)),
                             "file://" + os.path.realpath(self.tmp))

    def test_uuid_lookup_by_device_number_and_by_source(self):
        by = os.path.join(self.tmp, "by-uuid")
        os.makedirs(by)
        os.symlink("/dev/null", os.path.join(by, "NULL-UUID"))
        rdev = os.stat("/dev/null").st_rdev
        self.assertEqual(identity._uuid_for(rdev, "", by), "NULL-UUID")
        # btrfs-style: st_dev is virtual, the mount's source device matches
        self.assertEqual(identity._uuid_for(12345, "/dev/null", by), "NULL-UUID")
        self.assertIsNone(identity._uuid_for(12345, "/dev/zero", by))

    def test_real_system_root(self):
        if not os.path.isdir(identity.BY_UUID):
            self.skipTest("no /dev/disk/by-uuid")
        ident = identity.local_identity("/")
        self.assertTrue(ident.startswith("uuid://") or ident.startswith("file://"))


class HistoryMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.L = os.path.join(self.tmp, "home", "docs")
        self.R = os.path.join(self.tmp, "media", "USB", "docs")
        os.makedirs(self.L)
        os.makedirs(self.R)

    def fake_ids(self, mapping):
        """LocalFS.identity -> mapping[root]"""
        return mock.patch.object(LocalFS, "identity",
                                 property(lambda fs: mapping.get(fs.root, fs.uri)))

    def test_old_history_moves_to_the_new_key(self):
        lfs, rfs = LocalFS(self.L), LocalFS(self.R)
        rec = {"a.txt": {"is_dir": False, "size": 1, "lm": 1.0, "rm": 2.0}}
        baseline.save(lfs.uri, rfs.uri, rec)            # as BitTwin 1.2 stored it
        old_path = baseline._path(lfs.uri, rfs.uri)
        ids = {self.L: "uuid://HOME/docs", self.R: "uuid://USB/docs"}
        with self.fake_ids(ids):
            self.assertEqual(baseline.load_for(lfs, rfs), rec)
            self.assertFalse(os.path.exists(old_path))
            self.assertTrue(os.path.exists(baseline._path(ids[self.L], ids[self.R])))
            # and with the sides swapped
            swapped = baseline.load_for(rfs, lfs)
        self.assertEqual(swapped["a.txt"]["lm"], 2.0)

    def test_two_way_history_survives_a_new_mount_point(self):
        old = time.time() - 3600
        write(self.L, "keep.txt", b"k", old)
        write(self.L, "gone.txt", b"g", old)
        ids = {self.L: "uuid://HOME/docs", self.R: "uuid://USB/docs"}
        opts = Options(mode=SyncMode.TWO_WAY)
        with self.fake_ids(ids):
            lfs, rfs = LocalFS(self.L), LocalFS(self.R)
            session.synchronize(lfs, rfs, opts, session.compare(lfs, rfs, opts))
        # the stick comes back as /media/USB1, and gone.txt was deleted on the left
        moved = os.path.join(self.tmp, "media", "USB1", "docs")
        os.makedirs(os.path.dirname(moved))
        os.rename(self.R, moved)
        os.remove(os.path.join(self.L, "gone.txt"))
        ids[moved] = "uuid://USB/docs"
        with self.fake_ids(ids):
            items = session.compare(LocalFS(self.L), LocalFS(moved), opts)
        todo = [(i.rel, i.action) for i in items if i.action != Action.NONE]
        self.assertEqual(todo, [("gone.txt", Action.DELETE_RIGHT)])


if __name__ == "__main__":
    unittest.main()
