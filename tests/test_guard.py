"""Mass-deletion guard: an empty or missing source must not wipe the target."""

import os
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_engine import Base, write  # noqa: E402

from bittwin.core import guard, session  # noqa: E402
from bittwin.core.fs_local import LocalFS  # noqa: E402
from bittwin.core.model import Direction, Options, SyncMode  # noqa: E402


class GuardTests(Base):
    def check(self, **kw):
        opts = Options(**kw)
        lfs, rfs = LocalFS(self.L), LocalFS(self.R)
        return guard.deletion_guard(session.compare(lfs, rfs, opts), opts, lfs, rfs)

    def fill(self, root, n, prefix="f"):
        for i in range(n):
            write(root, f"{prefix}{i:04d}.txt", b"x", time.time() - 3600)

    def test_empty_source_mirror_is_blocked(self):
        self.fill(self.R, 3)
        g = self.check(mode=SyncMode.MIRROR)
        self.assertTrue(g.blocked)
        self.assertIn("left side is empty", g.empty_source[0])

    def test_empty_source_blocked_even_with_archive(self):
        self.fill(self.R, 3)
        self.assertTrue(self.check(mode=SyncMode.MIRROR, archive=True).blocked)

    def test_empty_source_right_to_left(self):
        self.fill(self.L, 3)
        g = self.check(mode=SyncMode.MIRROR, direction=Direction.RIGHT_TO_LEFT)
        self.assertTrue(g.blocked)
        self.assertIn("right side is empty", g.empty_source[0])

    def test_empty_target_is_fine(self):
        self.fill(self.L, 3)
        g = self.check(mode=SyncMode.MIRROR)
        self.assertFalse(g.needs_second_confirmation)

    def test_empty_side_two_way_with_history(self):
        self.fill(self.L, 3)
        self.run_sync(mode=SyncMode.TWO_WAY)
        for f in os.listdir(self.R):
            os.remove(os.path.join(self.R, f))
        g = self.check(mode=SyncMode.TWO_WAY)
        self.assertTrue(g.blocked)

    def test_update_never_triggers(self):
        self.fill(self.R, 50)
        self.assertFalse(self.check(mode=SyncMode.UPDATE).needs_second_confirmation)

    def test_percentage_threshold(self):
        self.fill(self.L, 60)
        self.fill(self.R, 60)
        self.fill(self.R, 40, prefix="extra")       # 40 of 100 target files = 40 %
        g = self.check(mode=SyncMode.MIRROR)
        self.assertFalse(g.blocked)
        self.assertEqual(len(g.mass_delete), 1)
        self.assertIn("40 of the 100", g.mass_delete[0])
        self.assertFalse(self.check(mode=SyncMode.MIRROR,
                                    mass_delete_percent=50).needs_second_confirmation)

    def test_small_folders_need_a_minimum(self):
        self.fill(self.L, 1)
        self.fill(self.R, 1)
        write(self.R, "old.txt", b"o")   # 1 of 2 = 50 %, but only one file
        self.assertFalse(self.check(mode=SyncMode.MIRROR).needs_second_confirmation)

    def test_count_threshold(self):
        self.fill(self.L, 1)
        self.fill(self.R, 30, prefix="extra")
        g = self.check(mode=SyncMode.MIRROR, mass_delete_count=20, mass_delete_percent=100)
        self.assertEqual(len(g.mass_delete), 1)

    def test_moves_do_not_count(self):
        self.fill(self.L, 20)
        self.run_sync(mode=SyncMode.MIRROR)
        os.makedirs(os.path.join(self.L, "sub"))
        for f in os.listdir(self.L):
            if f.endswith(".txt"):
                os.rename(os.path.join(self.L, f), os.path.join(self.L, "sub", f))
        self.assertFalse(self.check(mode=SyncMode.MIRROR).needs_second_confirmation)

    def test_unmounted_drive_hint(self):
        fs = LocalFS(self.L)
        with mock.patch("os.path.ismount", return_value=True):
            self.assertIn("empty mount point", guard.unmounted_hint(fs))
        with mock.patch("os.path.ismount", return_value=False), \
             mock.patch("os.path.realpath", return_value="/media/u/USB"):
            self.assertIn("removable drive", guard.unmounted_hint(fs))


class ConfirmDialogGuardTests(Base):
    def test_dialog_requires_tick_for_empty_source(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication(sys.argv)  # noqa: F841
        from bittwin.gui.dialogs import ConfirmDialog
        write(self.R, "precious.txt", b"p")
        opts = Options(mode=SyncMode.MIRROR)
        items = session.compare(LocalFS(self.L), LocalFS(self.R), opts)
        dlg = ConfirmDialog(items, opts, {}, "L", "R", "Mirror")
        self.assertFalse(dlg.go_btn.isEnabled())
        dlg.really.setChecked(True)
        self.assertTrue(dlg.go_btn.isEnabled())


if __name__ == "__main__":
    unittest.main()
