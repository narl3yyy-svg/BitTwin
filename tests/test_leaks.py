"""Long sessions must not accumulate threads, dialogs, timers or plans."""

import gc
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_engine  # noqa: E402,F401
from test_engine import write  # noqa: E402

from PyQt6.QtCore import QThread, QTimer  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

from bittwin.core.model import PlanItem  # noqa: E402


class GuiLeakTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.L, self.R = os.path.join(self.tmp, "L"), os.path.join(self.tmp, "R")
        for i in range(50):
            write(self.L, f"d/f{i}.txt", b"x", time.time() - 100)
        os.makedirs(self.R)

    def pump(self, win=None):
        deadline = time.time() + 30
        while win is not None and win.worker is not None and time.time() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        for _ in range(30):
            self.app.processEvents()
        # deferred deletions run when control returns to the event loop
        from PyQt6.QtCore import QCoreApplication, QEvent
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
        self.app.processEvents()

    def window(self):
        import bittwin.gui.main_window as mw
        win = mw.MainWindow()
        win.left_panel.set_local(self.L)
        win.right_panel.set_local(self.R)
        self.addCleanup(win.close)
        return mw, win

    def test_compares_and_syncs_free_their_workers_dialogs_and_plans(self):
        """Regression: every compare/sync used to leave its finished QThread (and
        the plan it held), every sync a QTimer, every dialog its QDialog."""
        mw, win = self.window()
        timers = len(win.findChildren(QTimer))
        with mock.patch.object(mw.ConfirmDialog, "exec", return_value=1), \
             mock.patch.object(mw.ResultDialog, "exec", return_value=1):
            for _ in range(3):
                win.compare()
                self.pump(win)
                win.start_sync()
                self.pump(win)
                self.pump(win)   # the automatic re-compare
                write(self.L, f"d/new{time.time()}.txt", b"y")
        self.pump(win)
        self.assertEqual(win.findChildren(QThread), [])
        self.assertEqual(win.findChildren(QDialog), [])
        self.assertEqual(len(win.findChildren(QTimer)), timers)
        gc.collect()
        plans = [o for o in gc.get_objects()
                 if isinstance(o, list) and o and type(o[0]) is PlanItem]
        self.assertLessEqual(len(plans), 1)

    def test_message_boxes_are_freed(self):
        from bittwin.gui.util import message
        mw, win = self.window()
        with mock.patch.object(QMessageBox, "exec", return_value=0):
            for _ in range(5):
                message(win, "info", "t", "x")
        self.pump()
        self.assertEqual(win.findChildren(QMessageBox), [])

    def test_running_worker_survives_its_parent(self):
        """A dialog closed while its worker still runs must not destroy the
        running thread (that aborts the whole program)."""
        from bittwin.gui.util import _ORPHANS, release_thread
        from bittwin.gui.workers import TaskWorker
        parent = QDialog()
        w = TaskWorker(None, None, lambda a, b, wk: time.sleep(0.3), parent)
        w.start()
        release_thread(w)
        parent.deleteLater()
        self.pump()
        self.assertIn(w, _ORPHANS)
        w.wait()
        self.pump()
        self.assertNotIn(w, _ORPHANS)

    def test_close_waits_for_a_worker_instead_of_aborting(self):
        mw, win = self.window()

        class Stuck:
            cancelled = False

            def cancel(self):
                self.cancelled = True

            def wait(self, ms):
                return False          # still finishing its current file

        win.worker = Stuck()
        from PyQt6.QtGui import QCloseEvent
        e = QCloseEvent()
        with mock.patch.object(mw.QMessageBox, "question",
                               return_value=QMessageBox.StandardButton.Yes):
            win.closeEvent(e)
        self.assertFalse(e.isAccepted())
        self.assertTrue(win.worker.cancelled)
        win.worker = None

    def test_late_sftp_connection_is_closed(self):
        """Regression: a connection finishing after the SFTP dialog closed was
        kept open for the rest of the session."""
        from bittwin.gui.dialogs import SFTPDialog
        dlg = SFTPDialog()
        fs = mock.Mock()
        dlg._connected(fs)            # dialog not shown / already closed
        fs.close.assert_called_once()
        self.assertIsNone(dlg._fs)
        dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
