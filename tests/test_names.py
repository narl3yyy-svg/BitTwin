"""Case-insensitive and FAT/exFAT/NTFS-style targets.

Most tests describe the target with FSCaps so they run anywhere. To also run
against real volumes, mount a vfat/exFAT image and point BITTWIN_TEST_FAT at
one or more writable folders on it (colon-separated), e.g.

  BITTWIN_TEST_FAT=/run/media/$USER/BTTEST:/run/media/$USER/BTVFAT \\
      python3 -m unittest tests.test_names -v
"""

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

from test_engine import Base, readb, write  # noqa: E402

from paramiko.sftp import SFTP_FAILURE  # noqa: E402
from paramiko import SFTPAttributes, SFTPServer  # noqa: E402

from bittwin.core import fscaps, session  # noqa: E402
from bittwin.core.executor import Executor  # noqa: E402
from bittwin.core.fs_local import LocalFS  # noqa: E402
from bittwin.core.model import (Action, Direction, Entry, FSCaps, Options, PlanItem,  # noqa: E402
                                Status, SyncMode)
from bittwin.core.planner import Planner  # noqa: E402
from sftp_helpers import HAVE_SSH_KEYGEN, RemoteRig  # noqa: E402
from sftp_server import _SFTP  # noqa: E402

FAT = FSCaps(case_insensitive=True, restricted_names=True, fstype="exfat")
EXT4 = FSCaps()
T = 1_700_000_000.0


def f(rel, size=3, mtime=T):
    return Entry(rel, False, size, mtime)


def d(rel):
    return Entry(rel, True)


def plan(left, right, caps_l=EXT4, caps_r=FAT, **kw):
    opts = Options(**kw)
    p = Planner(opts, caps={"L": caps_l, "R": caps_r})
    items = p.build({e.rel: e for e in left}, {e.rel: e for e in right})
    return {it.rel: it for it in items}


class PlannerNameTests(unittest.TestCase):
    def test_case_collision_is_skipped_not_merged(self):
        items = plan([f("Photo.JPG"), f("photo.jpg"), f("ok.txt")], [])
        for rel in ("Photo.JPG", "photo.jpg"):
            self.assertEqual(items[rel].status, Status.NAME_COLLISION)
            self.assertEqual(items[rel].action, Action.SKIP)
            self.assertIn(Action.COPY_LTR, items[rel].blocked)
        self.assertEqual(items["ok.txt"].action, Action.COPY_LTR)

    def test_collision_never_deletes_existing_target_file(self):
        items = plan([f("Photo.JPG"), f("photo.jpg")], [f("Photo.JPG")])
        self.assertEqual({it.action for it in items.values()}, {Action.SKIP})

    def test_collision_without_case_insensitive_target_is_normal(self):
        items = plan([f("Photo.JPG"), f("photo.jpg")], [], caps_r=EXT4)
        self.assertEqual({it.action for it in items.values()}, {Action.COPY_LTR})

    def test_colliding_folders_skip_their_contents(self):
        items = plan([d("Dir"), f("Dir/a"), d("dir"), f("dir/b")], [])
        for rel in ("Dir", "dir", "Dir/a", "dir/b"):
            self.assertEqual(items[rel].status, Status.NAME_COLLISION, rel)
            self.assertEqual(items[rel].action, Action.SKIP)

    def test_case_only_difference_is_the_same_file(self):
        items = plan([f("a.txt")], [f("A.txt")])
        self.assertEqual(list(items), ["a.txt"])
        it = items["a.txt"]
        self.assertEqual((it.status, it.action), (Status.EQUAL, Action.NONE))
        self.assertIn("case", it.note)

    def test_case_only_difference_mirror_does_not_delete(self):
        items = plan([f("a.txt", mtime=T + 100)], [f("A.txt")], mode=SyncMode.MIRROR)
        self.assertEqual([(i.rel, i.action) for i in items.values()],
                         [("a.txt", Action.COPY_LTR)])

    def test_case_insensitive_source_side_uses_target_spelling(self):
        # right is case-insensitive, left (target of rtl) is case-sensitive
        items = plan([f("a.txt")], [f("A.txt", mtime=T + 100)], caps_l=EXT4, caps_r=FAT,
                     direction=Direction.RIGHT_TO_LEFT)
        self.assertEqual(list(items), ["a.txt"])
        self.assertEqual(items["a.txt"].action, Action.COPY_RTL)

    def test_case_folding_in_folder_names(self):
        items = plan([d("Docs"), f("Docs/x.txt")], [d("docs"), f("docs/x.txt")])
        self.assertEqual(sorted(items), ["Docs", "Docs/x.txt"])
        self.assertTrue(all(i.action == Action.NONE for i in items.values()))

    def test_invalid_names_are_skipped(self):
        bad = ["a:b.txt", "q?.txt", 'say"hi', "back\\slash", "star*", "lt<", "gt>",
               "pipe|", "ctl\x01", "trail.", "trail ", "dir:x/inner.txt"]
        items = plan([f(n) for n in bad] + [f("fine.txt")], [])
        for n in bad:
            self.assertEqual(items[n].status, Status.INVALID_NAME, n)
            self.assertEqual(items[n].action, Action.SKIP, n)
            self.assertIn(Action.COPY_LTR, items[n].blocked, n)
        self.assertEqual(items["fine.txt"].action, Action.COPY_LTR)

    def test_invalid_name_only_matters_on_restricted_target(self):
        items = plan([f("a:b.txt")], [], caps_r=EXT4)
        self.assertEqual(items["a:b.txt"].action, Action.COPY_LTR)

    def test_two_way_checks_both_directions(self):
        items = plan([f("ok")], [f("a:b")], caps_l=FAT, caps_r=EXT4, mode=SyncMode.TWO_WAY)
        self.assertEqual(items["a:b"].status, Status.INVALID_NAME)
        self.assertEqual(items["ok"].action, Action.COPY_LTR)

    def test_reserved_names_warn_but_copy(self):
        # Linux exFAT/vfat drivers accept CON etc.; only Windows chokes on them.
        items = plan([f("CON"), f("nul.txt")], [])
        for n in ("CON", "nul.txt"):
            self.assertEqual(items[n].action, Action.COPY_LTR)
            self.assertIn("reserved", items[n].note)

    def test_needs_attention(self):
        from bittwin.gui.plan_model import needs_attention
        items = plan([f("a:b"), f("X"), f("x")], [])
        self.assertTrue(all(needs_attention(i) for i in items.values()))

    def test_executor_refuses_blocked_override(self):
        items = plan([f("a:b")], [])
        it = items["a:b"]
        it.action = Action.COPY_LTR  # e.g. picked by hand
        s = Executor(None, None, Options()).run([it])
        self.assertEqual(s.failed, 1)
        self.assertFalse(it.done)


class MountInfoTests(unittest.TestCase):
    SAMPLE = (
        "22 1 259:2 / / rw,relatime shared:1 - ext4 /dev/nvme0n1p2 rw\n"
        "94 22 7:0 / /run/media/u/MY\\040STICK rw,nosuid shared:301 - exfat /dev/sdb1 rw,uid=1000\n"
        "95 22 7:1 / /mnt/win rw - ntfs3 /dev/sdc1 rw\n"
        "96 22 7:2 / /mnt/old rw - fuseblk /dev/sdd1 rw\n"
        "97 22 0:5 / /mnt/share rw - cifs //srv/x rw\n"
        "98 22 7:3 / /mnt/fat rw - vfat /dev/sde1 rw\n"
    )

    def caps(self, path):
        with mock.patch("bittwin.core.fscaps._has_casefold_flag", return_value=False), \
             mock.patch("os.path.realpath", side_effect=lambda p: p):
            return fscaps.local_caps(path, self.SAMPLE)

    def test_types(self):
        self.assertEqual(self.caps("/run/media/u/MY STICK/photos"), FSCaps(True, True, "exfat"))
        self.assertEqual(self.caps("/run/media/u/MY STICK"), FSCaps(True, True, "exfat"))
        self.assertEqual(self.caps("/run/media/u/MY STICKER"), FSCaps(False, False, "ext4"))
        for p, t in (("/mnt/win/a", "ntfs3"), ("/mnt/old", "fuseblk"), ("/mnt/share/x", "cifs"),
                     ("/mnt/fat", "vfat")):
            self.assertEqual(self.caps(p), FSCaps(True, True, t))
        self.assertEqual(self.caps("/home/u"), FSCaps(False, False, "ext4"))

    def test_casefold_flag(self):
        with mock.patch("bittwin.core.fscaps._has_casefold_flag", return_value=True), \
             mock.patch("os.path.realpath", side_effect=lambda p: p):
            c = fscaps.local_caps("/home/u/games", self.SAMPLE)
        self.assertTrue(c.case_insensitive)
        self.assertFalse(c.restricted_names)

    def test_real_tmp_dir_is_case_sensitive(self):
        tmp = tempfile.mkdtemp()
        try:
            c = LocalFS(tmp).fs_capabilities()
        finally:
            shutil.rmtree(tmp)
        if c.fstype in fscaps.WINDOWS_LIKE:
            self.skipTest("temp folder is on a FAT-like filesystem")
        self.assertFalse(c.restricted_names)


class CaseInsensitiveLocalTests(Base):
    """Executor on real folders, with the right side described as FAT."""

    def run_fat(self, **kw):
        with mock.patch.object(LocalFS, "fs_capabilities",
                               lambda self_: FAT if self_.root == self.R else EXT4):
            return self.run_sync(**kw)

    def test_case_only_rename_copies_into_existing_name(self):
        # right (FAT) holds 'A.txt'; the newer left 'a.txt' must replace it, not
        # create a second file and then delete it.
        write(self.R, "A.txt", b"old", time.time() - 999)
        write(self.L, "a.txt", b"new", time.time())
        items, s = self.run_fat(mode=SyncMode.MIRROR, archive=False)
        self.assertEqual(s.failed, 0, s.errors)
        self.assertEqual([(i.rel, i.action) for i in items], [("a.txt", Action.COPY_LTR)])

    def test_rtl_from_case_insensitive_side_writes_target_spelling(self):
        write(self.R, "A.txt", b"new", time.time())
        write(self.L, "a.txt", b"old", time.time() - 999)
        items, s = self.run_fat(mode=SyncMode.MIRROR, direction=Direction.RIGHT_TO_LEFT,
                                archive=False)
        self.assertEqual(s.failed, 0, s.errors)
        self.assertEqual(sorted(os.listdir(self.L)), ["a.txt"])
        self.assertEqual(readb(os.path.join(self.L, "a.txt")), b"new")


class _CaseInsensitiveServer(_SFTP):
    """Looks up the last path component case-insensitively and refuses ':'
    (like an SFTP server on Windows or on an exFAT disk)."""

    def _real(self, path):
        real = super()._real(path)
        parent, name = os.path.split(real)
        if not os.path.exists(real) and os.path.isdir(parent):
            for n in os.listdir(parent):
                if n.casefold() == name.casefold():
                    return os.path.join(parent, n)
        return real

    def open(self, path, flags, attr):
        if ":" in path:
            return SFTP_FAILURE
        return super().open(path, flags, attr)


@unittest.skipUnless(HAVE_SSH_KEYGEN, "ssh-keygen not installed")
class SFTPProbeTests(unittest.TestCase):
    def _caps(self, cls):
        rig = RemoteRig(cls)
        self.addCleanup(rig.close)
        rfs = rig.open()
        caps = rfs.fs_capabilities()
        self.assertEqual(os.listdir(rig.R), [])  # probe files cleaned up
        return caps

    def test_normal_server_is_case_sensitive(self):
        self.assertEqual(self._caps(_SFTP), FSCaps(False, False, "sftp"))

    def test_case_insensitive_server_is_detected(self):
        self.assertEqual(self._caps(_CaseInsensitiveServer), FSCaps(True, True, "sftp"))


FAT_DIRS = [p for p in os.environ.get("BITTWIN_TEST_FAT", "").split(":") if p]


@unittest.skipUnless(FAT_DIRS, "set BITTWIN_TEST_FAT to folders on mounted vfat/exFAT volumes")
class RealFatVolumeTests(unittest.TestCase):
    def test_sync_to_fat_volume(self):
        for target_root in FAT_DIRS:
            with self.subTest(target=target_root):
                src = tempfile.mkdtemp()
                dst = tempfile.mkdtemp(dir=target_root)
                try:
                    old = time.time() - 3600
                    files = {"Photo.JPG": b"upper", "photo.jpg": b"lower", "a:b.txt": b"c",
                             "trail.": b"dot", "ok.txt": b"ok", "Docs/x.txt": b"x"}
                    for n, data in files.items():
                        write(src, n, data, old)
                    write(dst, "DOCS/X.TXT", b"x", old)  # same file, other case
                    lfs, rfs = LocalFS(src), LocalFS(dst)
                    self.assertTrue(rfs.fs_capabilities().case_insensitive)
                    opts = Options(mode=SyncMode.MIRROR, archive=False)
                    items = session.compare(lfs, rfs, opts)
                    s = session.synchronize(lfs, rfs, opts, items)
                    self.assertEqual(s.failed, 0, s.errors)
                    self.assertEqual(sorted(os.listdir(dst)), ["DOCS", "ok.txt"])
                    again = session.compare(lfs, rfs, opts)
                    self.assertEqual([i.rel for i in again if i.action not in
                                      (Action.NONE, Action.SKIP)], [])
                finally:
                    shutil.rmtree(src, ignore_errors=True)
                    shutil.rmtree(dst, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
