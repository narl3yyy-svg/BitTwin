"""Smoke test of the real window (headless) plus checks that file names are
always shown as plain text, never interpreted as HTML."""

import os
import shutil
import sys
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_engine  # noqa: E402,F401  (temp XDG folders, so real settings are untouched)
from test_engine import write  # noqa: E402

try:
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)
        from bittwin.gui import theme
        theme.apply(cls.app, "dark")

    def test_file_names_are_escaped(self):
        from bittwin.core.model import Action, Entry, PlanItem, Status
        from bittwin.gui.plan_model import PlanModel
        evil = "<img src='x'><b>bold</b>.txt"
        m = PlanModel()
        m.set_items([PlanItem(evil, Entry(evil, False, 1, 0), None, Status.LEFT_ONLY,
                              Action.COPY_LTR, note="<i>n</i>", error="<u>e</u>")])
        tip = m.data(m.index(0, 0), Qt.ItemDataRole.ToolTipRole)
        self.assertNotIn("<img", tip)
        self.assertIn("&lt;img", tip)
        self.assertNotIn("<u>", tip)

    def test_window_compares_and_syncs(self):
        import bittwin.gui.main_window as mw
        tmp = tempfile.mkdtemp()
        try:
            L, R = os.path.join(tmp, "L"), os.path.join(tmp, "R")
            os.makedirs(R)
            write(L, "a/b.txt", b"hello")
            write(L, "<b>tricky<i>.txt", b"x")
            write(R, ".bittwin-archive/2024-01-01_000000/old.bin", b"z" * 2048)
            win = mw.MainWindow()
            win.left_panel.set_local(L)
            win.right_panel.set_local(R)
            self.assertEqual(win.left_panel.path_label.textFormat(), Qt.TextFormat.PlainText)
            win.compare()
            deadline = time.time() + 20
            while win.worker is not None and time.time() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            self.assertIsNone(win.worker)
            self.assertTrue(win.sync_btn.isEnabled())
            self.assertEqual(sorted(i.rel for i in win.items), ["<b>tricky<i>.txt", "a", "a/b.txt"])
            self.assertIn("archive 2.0 KB", win.right_panel.meta.text())
            self.assertNotIn("archive", win.left_panel.meta.text())
            win.close()
        finally:
            shutil.rmtree(tmp)


    def test_newer_wins_forced_off_without_archive(self):
        from bittwin.core.model import Options
        from bittwin.gui.dialogs import SettingsDialog
        self.assertFalse(Options().conflict_newer_wins)       # default is off
        dlg = SettingsDialog(Options(conflict_newer_wins=True, archive=False), "system")
        self.assertFalse(dlg.newer.isEnabled())
        self.assertFalse(dlg.newer.isChecked())
        dlg.archive.setChecked(True)                           # the user's choice returns
        self.assertTrue(dlg.newer.isEnabled() and dlg.newer.isChecked())
        dlg.archive.setChecked(False)
        o = Options()
        dlg.apply_to(o)
        self.assertTrue(o.conflict_newer_wins)                 # kept, but not effective
        from bittwin.core.model import newer_wins_effective
        self.assertFalse(newer_wins_effective(o))

    def _wait(self, win):
        deadline = time.time() + 30
        while win.worker is not None and time.time() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertIsNone(win.worker)

    def test_scrub_finds_and_repairs_corruption(self):
        from unittest import mock
        import bittwin.gui.main_window as mw
        from bittwin.core import session
        from bittwin.core.fs_local import LocalFS
        from bittwin.core.model import Options
        from test_scrub import rot
        tmp = tempfile.mkdtemp()
        try:
            L, R = os.path.join(tmp, "L"), os.path.join(tmp, "R")
            os.makedirs(R)
            write(L, "<b>x</b>.bin", os.urandom(5000), time.time() - 100)
            lfs, rfs = LocalFS(L), LocalFS(R)
            session.synchronize(lfs, rfs, Options(), session.compare(lfs, rfs, Options()))
            rot(os.path.join(R, "<b>x</b>.bin"))
            win = mw.MainWindow()
            win.left_panel.set_local(L)
            win.right_panel.set_local(R)
            seen = {}

            def fake_exec(dlg):
                seen["title"] = dlg.findChildren(mw.QLabel)[0].text()
                dlg._repair()
                return 1

            with mock.patch.object(mw.ScrubDialog, "exec", fake_exec), \
                 mock.patch.object(mw.ResultDialog, "exec", lambda d: 1):
                win.start_scrub()
                self._wait(win)
                self.app.processEvents()
                self._wait(win)       # repair
                self.app.processEvents()
                self._wait(win)       # re-compare
            self.assertIn("1 corrupted", seen["title"])
            self.assertEqual(session.scrub(lfs, rfs, Options()).corrupted, [])
            win.close()
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
