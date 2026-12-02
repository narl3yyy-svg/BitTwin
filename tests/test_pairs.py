"""Saved folder pairs."""

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_engine  # noqa: E402,F401

from bittwin.core import pairs  # noqa: E402
from bittwin.core.fs_sftp import SFTPConfig  # noqa: E402
from bittwin.core.location import Location  # noqa: E402
from bittwin.core.model import CompareMethod, Direction, Options, SyncMode  # noqa: E402


class PairStoreTests(unittest.TestCase):
    def setUp(self):
        if os.path.exists(pairs.pairs_path()):
            os.remove(pairs.pairs_path())
        self.sftp = SFTPConfig("example.org", 2222, "me", "key", "~/.ssh/id_ed25519",
                               passphrase="SECRET-PASSPHRASE", password="SECRET-PW",
                               remote_path="/backup", remember_secret=True)

    def pair(self, name="Photos"):
        return pairs.Pair(name, Location("local", "/home/me/Pictures"),
                          Location("sftp", sftp=self.sftp), SyncMode.TWO_WAY,
                          Direction.RIGHT_TO_LEFT, CompareMethod.CONTENT, ["*.tmp"])

    def test_save_load_roundtrip_private_and_secret_free(self):
        pairs.save(self.pair())
        mode = stat.S_IMODE(os.stat(pairs.pairs_path()).st_mode)
        self.assertEqual(mode, 0o600)
        with open(pairs.pairs_path(), encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("SECRET", text)
        p = pairs.get("Photos")
        self.assertEqual((p.mode, p.direction, p.compare, p.excludes),
                         (SyncMode.TWO_WAY, Direction.RIGHT_TO_LEFT, CompareMethod.CONTENT,
                          ["*.tmp"]))
        self.assertEqual(p.left.path, "/home/me/Pictures")
        self.assertEqual((p.right.sftp.host, p.right.sftp.port, p.right.sftp.remote_path),
                         ("example.org", 2222, "/backup"))
        self.assertEqual(p.right.sftp.passphrase, "")
        self.assertEqual(pairs.last(), "Photos")

    def test_rename_delete_last(self):
        pairs.save(self.pair("A"))
        pairs.save(self.pair("B"))
        self.assertEqual(pairs.names(), ["A", "B"])
        pairs.rename("B", "C")
        self.assertEqual(pairs.names(), ["A", "C"])
        self.assertEqual(pairs.last(), "C")
        with self.assertRaises(ValueError):
            pairs.rename("A", "C")
        pairs.delete("C")
        self.assertEqual(pairs.names(), ["A"])
        self.assertIsNone(pairs.last())
        with self.assertRaises(ValueError):
            pairs.save(self.pair("bad\nname"))

    def test_apply_keeps_global_settings_and_required_excludes(self):
        pairs.save(self.pair())
        opts = pairs.get("Photos").apply_to(Options(archive=False, retries=5))
        self.assertEqual((opts.archive, opts.retries, opts.mode), (False, 5, SyncMode.TWO_WAY))
        self.assertIn(".bittwin-archive", opts.excludes)
        self.assertIn("*.bittwin-tmp", opts.excludes)

    def test_damaged_entry_does_not_lose_others(self):
        pairs.save(self.pair("Good"))
        with open(pairs.pairs_path(), encoding="utf-8") as f:
            data = json.load(f)
        data["pairs"]["Bad"] = {"mode": "nonsense"}
        with open(pairs.pairs_path(), "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.assertEqual([p.name for p in pairs.load_all()], ["Good"])

    def test_unknown_keys_are_ignored(self):
        loc = Location.from_dict({"kind": "sftp", "sftp": {"host": "h", "passphrase": "x",
                                                            "evil": 1}})
        self.assertEqual((loc.sftp.host, loc.sftp.passphrase), ("h", ""))


class PairGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        if os.path.exists(pairs.pairs_path()):
            os.remove(pairs.pairs_path())
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.L, self.R = os.path.join(self.tmp, "L"), os.path.join(self.tmp, "R")
        os.makedirs(self.L)
        os.makedirs(self.R)

    def test_save_and_load_and_offer_last(self):
        import bittwin.gui.main_window as mw
        win = mw.MainWindow()
        win.left_panel.set_local(self.L)
        win.right_panel.set_local(self.R)
        win.set_mode(SyncMode.UPDATE)
        with mock.patch("PyQt6.QtWidgets.QInputDialog.getText", return_value=("<b>Mine</b>", True)):
            win.save_pair()
        self.assertEqual(pairs.names(), ["<b>Mine</b>"])
        win.left_panel.set_local(self.R)
        win.set_mode(SyncMode.MIRROR)
        win.load_pair("<b>Mine</b>")
        self.assertEqual(win.left_panel.location.path, self.L)
        self.assertEqual(win.opts.mode, SyncMode.UPDATE)
        win.close()
        # a new window offers the last pair, as plain text, and loads it on click
        win2 = mw.MainWindow()
        win2.left_panel.set_location(Location())
        self.assertFalse(win2.last_pair_btn.isHidden())
        self.assertIn("<b>Mine</b>", win2.last_pair_btn.text())  # QPushButton: plain text
        win2.last_pair_btn.click()
        self.assertEqual(win2.right_panel.location.path, self.R)
        self.assertTrue(win2.last_pair_btn.isHidden())
        win2.close()

    def test_manage_dialog(self):
        from bittwin.gui.dialogs import PairsDialog
        pairs.save(pairs.Pair("X", Location("local", self.L), Location("local", self.R)))
        dlg = PairsDialog()
        self.assertEqual(dlg.list.count(), 1)
        with mock.patch("PyQt6.QtWidgets.QInputDialog.getText", return_value=("Y", True)):
            dlg._rename()
        self.assertEqual(pairs.names(), ["Y"])
        from PyQt6.QtWidgets import QMessageBox
        with mock.patch("bittwin.gui.dialogs.QMessageBox.exec",
                        return_value=QMessageBox.StandardButton.Yes):
            dlg._delete()
        self.assertEqual(pairs.names(), [])


if __name__ == "__main__":
    unittest.main()
