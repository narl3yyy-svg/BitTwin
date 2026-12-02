"""Archive manager: list runs, restore with the verified copy, prune on request."""

import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_engine import Base, readb, write  # noqa: E402

from bittwin.core import archive  # noqa: E402
from bittwin.core.fs_local import LocalFS  # noqa: E402
from bittwin.core.model import ARCHIVE_DIR, SyncMode, UnsafePath  # noqa: E402
from sftp_helpers import HAVE_SSH_KEYGEN, RemoteRig  # noqa: E402


def make_run(root, stamp, files):
    for rel, data in files.items():
        write(root, f"{ARCHIVE_DIR}/{stamp}/{rel}", data, 1_600_000_000)


class ArchiveTests(Base):
    def test_runs_from_real_syncs(self):
        write(self.L, "a.txt", b"new", time.time())
        write(self.R, "a.txt", b"old a", time.time() - 999)
        write(self.R, "gone/deep.txt", b"removed", time.time() - 999)
        self.run_sync(mode=SyncMode.MIRROR)
        runs = archive.list_runs(LocalFS(self.R))
        self.assertEqual(len(runs), 1)
        self.assertEqual(sorted(e.rel for e in runs[0].files), ["a.txt", "gone/deep.txt"])
        self.assertEqual(runs[0].size, len(b"old a") + len(b"removed"))
        self.assertIsNotNone(runs[0].when)
        self.assertEqual(archive.usage(LocalFS(self.R)), (1, 2, 12))
        self.assertEqual(archive.list_runs(LocalFS(self.L)), [])

    def test_restore_one_file_archives_current_version(self):
        make_run(self.R, "2024-01-02_030405", {"docs/x.txt": b"archived", "y.txt": b"y"})
        write(self.R, "docs/x.txt", b"current", time.time())
        fs = LocalFS(self.R)
        res = archive.restore(fs, "2024-01-02_030405", ["docs/x.txt"])
        self.assertEqual(res.errors, [])
        self.assertEqual(readb(os.path.join(self.R, "docs/x.txt")), b"archived")
        self.assertEqual(int(os.stat(os.path.join(self.R, "docs/x.txt")).st_mtime), 1_600_000_000)
        self.assertFalse(os.path.exists(os.path.join(self.R, "y.txt")))
        runs = archive.list_runs(fs)
        self.assertEqual(len(runs), 2)        # the replaced current version went to a new run
        newest = runs[-1]
        self.assertEqual([(e.rel, e.size) for e in newest.files], [("docs/x.txt", 7)])
        self.assertTrue(os.path.exists(            # archived copy is kept
            os.path.join(self.R, ARCHIVE_DIR, "2024-01-02_030405", "docs/x.txt")))

    def test_restore_whole_run_into_missing_folders(self):
        make_run(self.R, "2024-01-02_030405", {"a/b/c.txt": b"c", "top.txt": b"t"})
        res = archive.restore(LocalFS(self.R), "2024-01-02_030405")
        self.assertEqual(sorted(res.restored), ["a/b/c.txt", "top.txt"])
        self.assertEqual(readb(os.path.join(self.R, "a/b/c.txt")), b"c")

    def test_restore_refuses_folder_in_the_way(self):
        make_run(self.R, "2024-01-02_030405", {"x": b"file"})
        os.makedirs(os.path.join(self.R, "x"))
        res = archive.restore(LocalFS(self.R), "2024-01-02_030405")
        self.assertEqual(len(res.errors), 1)
        self.assertTrue(os.path.isdir(os.path.join(self.R, "x")))

    def test_prune_plan_and_delete(self):
        stamps = ["2020-01-01_000000", "2023-06-01_120000", "2024-03-01_120000",
                  "2024-04-01_120000", "unparseable"]
        for st in stamps:
            make_run(self.R, st, {"f.txt": b"12345"})
        fs = LocalFS(self.R)
        runs = archive.list_runs(fs)
        now = time.mktime(time.strptime("2024-04-02_000000", archive.STAMP_FORMAT))
        by_age = archive.prune_plan(runs, older_than_days=60, now=now)
        self.assertEqual([r.stamp for r in by_age], ["2020-01-01_000000", "2023-06-01_120000"])
        keep2 = archive.prune_plan(runs, keep_last=2, now=now)
        self.assertEqual([r.stamp for r in keep2],
                         ["2020-01-01_000000", "2023-06-01_120000", "2024-03-01_120000"])
        n = archive.delete_runs(fs, [r.stamp for r in by_age])
        self.assertEqual(n, 2)
        self.assertEqual([r.stamp for r in archive.list_runs(fs)],
                         ["2024-03-01_120000", "2024-04-01_120000", "unparseable"])

    def test_symlinked_archive_is_refused(self):
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside)
        make_run(outside, "x", {"precious.txt": b"p"})
        os.symlink(os.path.join(outside, ARCHIVE_DIR), os.path.join(self.R, ARCHIVE_DIR))
        fs = LocalFS(self.R)
        with self.assertRaises(UnsafePath):
            archive.list_runs(fs)
        with self.assertRaises(UnsafePath):
            archive.delete_runs(fs, ["x"])
        self.assertTrue(os.path.exists(os.path.join(outside, ARCHIVE_DIR, "x", "precious.txt")))

    def test_bad_run_names_are_refused(self):
        make_run(self.L, "2024-01-02_030405", {"a": b"a"})
        for bad in ("../x", "..", ""):
            with self.assertRaises(UnsafePath, msg=bad):
                archive.delete_runs(LocalFS(self.L), [bad])


@unittest.skipUnless(HAVE_SSH_KEYGEN, "ssh-keygen not installed")
class SFTPArchiveTests(unittest.TestCase):
    def test_list_restore_prune_over_sftp(self):
        rig = RemoteRig()
        self.addCleanup(rig.close)
        make_run(rig.R, "2024-01-02_030405", {"d/x.txt": b"archived"})
        make_run(rig.R, "2024-02-02_030405", {"y.txt": b"y"})
        write(rig.R, "d/x.txt", b"current")
        fs = rig.open()
        runs = archive.list_runs(fs)
        self.assertEqual([r.stamp for r in runs], ["2024-01-02_030405", "2024-02-02_030405"])
        res = archive.restore(fs, "2024-01-02_030405", ["d/x.txt"])
        self.assertEqual(res.errors, [])
        self.assertEqual(readb(os.path.join(rig.R, "d/x.txt")), b"archived")
        archive.delete_runs(fs, ["2024-02-02_030405"])
        self.assertFalse(os.path.exists(os.path.join(rig.R, ARCHIVE_DIR, "2024-02-02_030405")))



class ArchiveDialogTests(Base):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def wait(self, dlg):
        deadline = time.time() + 20
        while (dlg.worker is not None or dlg.info.text().endswith("…")) \
                and time.time() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        for _ in range(5):
            self.app.processEvents()

    def test_restore_and_prune_from_the_dialog(self):
        from unittest import mock
        from PyQt6.QtWidgets import QMessageBox
        from bittwin.core.location import Location
        from bittwin.gui import dialogs
        make_run(self.R, "2024-01-02_030405", {"<b>x</b>.txt": b"archived"})
        dlg = dialogs.ArchiveDialog([("Right", Location("local", self.R))])
        self.wait(dlg)
        top = dlg.tree.topLevelItem(0)
        self.assertEqual(top.childCount(), 1)
        self.assertEqual(top.child(0).text(0), "<b>x</b>.txt")
        top.child(0).setSelected(True)
        yes = QMessageBox.StandardButton.Yes
        with mock.patch.object(dialogs.QMessageBox, "exec", return_value=yes), \
             mock.patch.object(dialogs, "message"):
            dlg._restore()
            self.wait(dlg)
        self.assertEqual(readb(os.path.join(self.R, "<b>x</b>.txt")), b"archived")
        with mock.patch.object(dialogs.PruneDialog, "exec", return_value=1), \
             mock.patch.object(dialogs.PruneDialog, "days", return_value=None), \
             mock.patch.object(dialogs.PruneDialog, "keep", return_value=0), \
             mock.patch.object(dialogs.QMessageBox, "exec", return_value=yes):
            dlg._prune()
            self.wait(dlg)
        self.assertEqual(archive.list_runs(LocalFS(self.R)), [])
        dlg.close()


if __name__ == "__main__":
    unittest.main()
