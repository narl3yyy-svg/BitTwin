"""Moved and renamed files are renamed on the other side, not copied again."""

import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_engine import Base, archived_files, readb, write  # noqa: E402
from test_scrub import rot  # noqa: E402

from bittwin.core import session  # noqa: E402
from bittwin.core.fs_local import LocalFS  # noqa: E402
from bittwin.core.model import Action, Options, Status, SyncMode  # noqa: E402
from sftp_helpers import HAVE_SSH_KEYGEN, RemoteRig  # noqa: E402


def pending(items):
    return sorted((i.rel, i.action) for i in items if i.action not in (Action.NONE, Action.SKIP))


class MoveTests(Base):
    def setUp(self):
        super().setUp()
        old = time.time() - 3600
        write(self.L, "photos/2023/a.jpg", os.urandom(40_000), old)
        write(self.L, "photos/2023/b.jpg", os.urandom(50_000), old)
        write(self.L, "notes.txt", b"some notes", old)
        write(self.L, "empty.txt", b"", old)

    def compare(self, **kw):
        return session.compare(LocalFS(self.L), LocalFS(self.R), Options(**kw))

    def sync(self, items, **kw):
        return session.synchronize(LocalFS(self.L), LocalFS(self.R), Options(**kw), items)

    def test_mirror_rename_is_a_move(self):
        self.run_sync(mode=SyncMode.MIRROR)
        inode = os.stat(os.path.join(self.R, "notes.txt")).st_ino
        os.rename(os.path.join(self.L, "notes.txt"), os.path.join(self.L, "renamed.txt"))
        items = self.compare(mode=SyncMode.MIRROR)
        self.assertEqual(pending(items), [("renamed.txt", Action.MOVE_RIGHT)])
        mv = [i for i in items if i.rel == "renamed.txt"][0]
        self.assertEqual((mv.status, mv.move_from), (Status.MOVED, "notes.txt"))
        old = [i for i in items if i.rel == "notes.txt"][0]
        self.assertEqual(old.moved_to, "renamed.txt")
        s = self.sync(items, mode=SyncMode.MIRROR)
        self.assertEqual((s.failed, s.moved, s.copied, s.deleted), (0, 1, 0, 0), s.errors)
        self.assertFalse(os.path.exists(os.path.join(self.R, "notes.txt")))
        self.assertEqual(os.stat(os.path.join(self.R, "renamed.txt")).st_ino, inode)
        self.assertEqual(archived_files(self.R), [])
        self.assertEqual(pending(self.compare(mode=SyncMode.MIRROR)), [])

    def test_folder_rename_moves_every_file(self):
        self.run_sync(mode=SyncMode.MIRROR)
        os.rename(os.path.join(self.L, "photos/2023"), os.path.join(self.L, "photos/holiday"))
        items = self.compare(mode=SyncMode.MIRROR)
        self.assertEqual(pending(items), [("photos/2023", Action.DELETE_RIGHT),
                                          ("photos/holiday", Action.MKDIR_RIGHT),
                                          ("photos/holiday/a.jpg", Action.MOVE_RIGHT),
                                          ("photos/holiday/b.jpg", Action.MOVE_RIGHT)])
        s = self.sync(items, mode=SyncMode.MIRROR)
        self.assertEqual((s.failed, s.moved, s.copied), (0, 2, 0), s.errors)
        self.assertFalse(os.path.exists(os.path.join(self.R, "photos/2023")))
        self.assertEqual(pending(self.compare(mode=SyncMode.MIRROR)), [])

    def test_two_way_move_on_either_side(self):
        self.run_sync(mode=SyncMode.TWO_WAY)
        os.makedirs(os.path.join(self.R, "archive"))
        os.rename(os.path.join(self.R, "notes.txt"), os.path.join(self.R, "archive/notes.txt"))
        os.rename(os.path.join(self.L, "photos/2023/a.jpg"), os.path.join(self.L, "a.jpg"))
        items = self.compare(mode=SyncMode.TWO_WAY)
        self.assertEqual(pending(items), [("a.jpg", Action.MOVE_RIGHT),
                                          ("archive", Action.MKDIR_LEFT),
                                          ("archive/notes.txt", Action.MOVE_LEFT)])
        s = self.sync(items, mode=SyncMode.TWO_WAY)
        self.assertEqual((s.failed, s.moved, s.copied, s.deleted), (0, 2, 0, 0), s.errors)
        self.assertEqual(pending(self.compare(mode=SyncMode.TWO_WAY)), [])
        self.assertEqual(readb(os.path.join(self.L, "archive/notes.txt")), b"some notes")

    def test_changed_old_copy_falls_back_to_copy(self):
        self.run_sync(mode=SyncMode.MIRROR)
        os.rename(os.path.join(self.L, "notes.txt"), os.path.join(self.L, "renamed.txt"))
        items = self.compare(mode=SyncMode.MIRROR)
        rot(os.path.join(self.R, "notes.txt"))  # target copy silently differs
        s = self.sync(items, mode=SyncMode.MIRROR)
        self.assertEqual((s.failed, s.moved, s.copied, s.deleted), (0, 0, 1, 1), s.errors)
        self.assertEqual(readb(os.path.join(self.R, "renamed.txt")), b"some notes")
        self.assertFalse(os.path.exists(os.path.join(self.R, "notes.txt")))
        self.assertEqual(len(archived_files(self.R)), 1)  # the old copy, archived
        self.assertEqual(pending(self.compare(mode=SyncMode.MIRROR)), [])

    def test_override_to_copy_still_removes_old_path(self):
        self.run_sync(mode=SyncMode.MIRROR)
        os.rename(os.path.join(self.L, "notes.txt"), os.path.join(self.L, "renamed.txt"))
        items = self.compare(mode=SyncMode.MIRROR)
        mv = [i for i in items if i.rel == "renamed.txt"][0]
        mv.action = Action.COPY_LTR  # right-click: copy instead
        s = self.sync(items, mode=SyncMode.MIRROR)
        self.assertEqual((s.failed, s.moved, s.copied, s.deleted), (0, 0, 1, 1), s.errors)
        self.assertEqual(pending(self.compare(mode=SyncMode.MIRROR)), [])

    def test_no_stored_hash_means_no_move(self):
        self.run_sync(mode=SyncMode.MIRROR)
        from bittwin.core import baseline
        lfs, rfs = LocalFS(self.L), LocalFS(self.R)
        hist = baseline.load(lfs.uri, rfs.uri)
        for rec in hist.values():
            rec.pop("sha", None)
        baseline.save(lfs.uri, rfs.uri, hist)
        os.rename(os.path.join(self.L, "notes.txt"), os.path.join(self.L, "renamed.txt"))
        self.assertEqual(pending(self.compare(mode=SyncMode.MIRROR)),
                         [("notes.txt", Action.DELETE_RIGHT), ("renamed.txt", Action.COPY_LTR)])

    def test_update_mode_never_moves(self):
        self.run_sync(mode=SyncMode.UPDATE)
        os.rename(os.path.join(self.L, "notes.txt"), os.path.join(self.L, "renamed.txt"))
        self.assertEqual(pending(self.compare(mode=SyncMode.UPDATE)),
                         [("renamed.txt", Action.COPY_LTR)])

    def test_failed_move_keeps_history(self):
        self.run_sync(mode=SyncMode.TWO_WAY)
        os.rename(os.path.join(self.L, "notes.txt"), os.path.join(self.L, "renamed.txt"))
        items = self.compare(mode=SyncMode.TWO_WAY)
        from unittest import mock
        with mock.patch.object(LocalFS, "move", side_effect=OSError("disk gone")):
            s = self.sync(items, mode=SyncMode.TWO_WAY)
        self.assertEqual(s.failed, 1)
        # notes.txt must not come back to the left as a "new" file
        self.assertEqual(pending(self.compare(mode=SyncMode.TWO_WAY)),
                         [("renamed.txt", Action.MOVE_RIGHT)])


@unittest.skipUnless(HAVE_SSH_KEYGEN, "ssh-keygen not installed")
class SFTPMoveTests(unittest.TestCase):
    def test_move_on_sftp_target(self):
        rig = RemoteRig()
        self.addCleanup(rig.close)
        write(rig.L, "dir/file.bin", os.urandom(10_000), time.time() - 3600)
        rfs, lfs = rig.open(), LocalFS(rig.L)
        opts = Options(mode=SyncMode.MIRROR)
        session.synchronize(lfs, rfs, opts, session.compare(lfs, rfs, opts))
        os.rename(os.path.join(rig.L, "dir"), os.path.join(rig.L, "moved"))
        items = session.compare(lfs, rfs, opts)
        self.assertIn(("moved/file.bin", Action.MOVE_RIGHT), pending(items))
        s = session.synchronize(lfs, rfs, opts, items)
        self.assertEqual((s.failed, s.moved, s.copied), (0, 1, 0), s.errors)
        self.assertEqual(sorted(os.listdir(rig.R)), ["moved"])
        self.assertEqual(pending(session.compare(lfs, rfs, opts)), [])


if __name__ == "__main__":
    unittest.main()
