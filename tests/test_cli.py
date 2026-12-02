"""The command line drives the same engine: exit codes, JSON, confirmations,
the mass-deletion guard, scrub/repair, saved pairs and SFTP sides."""

import io
import json
import os
import subprocess
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_engine import Base, readb, write  # noqa: E402
from test_scrub import rot  # noqa: E402

from bittwin import cli  # noqa: E402
from bittwin.core import pairs  # noqa: E402
from bittwin.core.fs_sftp import known_hosts_path  # noqa: E402
from bittwin.core.location import Location  # noqa: E402
from bittwin.core.model import Options, SyncMode  # noqa: E402
from sftp_helpers import HAVE_SSH_KEYGEN, RemoteRig  # noqa: E402


class TTY(io.StringIO):
    def isatty(self):
        return True


def run(*argv, stdin="", tty=False, options=None, cancel=None):
    out, err = io.StringIO(), io.StringIO()
    inp = TTY(stdin) if tty else io.StringIO(stdin)
    r = cli.Runner(out, err, inp, cancel=cancel, options=options or Options())
    code = cli.main(list(argv), runner=r)
    return code, out.getvalue(), err.getvalue()


class CliTests(Base):
    def setUp(self):
        super().setUp()
        write(self.L, "a.txt", b"alpha", time.time() - 100)
        write(self.L, "sub/b.bin", os.urandom(3000), time.time() - 100)

    def test_compare_exit_codes_and_json(self):
        code, out, _ = run("compare", self.L, self.R, "--json")
        self.assertEqual(code, cli.EXIT_DIFF)
        data = json.loads(out)
        self.assertFalse(data["in_sync"])
        self.assertEqual(sorted(i["path"] for i in data["items"]), ["a.txt", "sub", "sub/b.bin"])
        self.assertEqual(run("sync", self.L, self.R, "--yes")[0], cli.EXIT_OK)
        self.assertEqual(run("compare", self.L, self.R)[0], cli.EXIT_OK)
        self.assertEqual(run("verify", self.L, self.R)[0], cli.EXIT_OK)
        write(self.R, "a.txt", b"ALPHA", os.stat(os.path.join(self.L, "a.txt")).st_mtime)
        self.assertEqual(run("compare", self.L, self.R)[0], cli.EXIT_OK)  # same size + date
        self.assertEqual(run("verify", self.L, self.R)[0], cli.EXIT_DIFF)  # but not the bytes

    def test_sync_asks_and_needs_terminal_or_yes(self):
        code, _, err = run("sync", self.L, self.R)              # not a terminal
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("--yes", err)
        code, _, _ = run("sync", self.L, self.R, stdin="n\n", tty=True)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(os.listdir(self.R), [])
        code, out, _ = run("sync", self.L, self.R, stdin="y\n", tty=True)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(readb(os.path.join(self.R, "a.txt")), b"alpha")

    def test_mode_and_direction(self):
        write(self.R, "only-right.txt", b"r")
        code, out, _ = run("sync", self.L, self.R, "--mode", "update", "--yes", "--json")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertTrue(os.path.exists(os.path.join(self.R, "only-right.txt")))
        code, _, _ = run("sync", self.L, self.R, "--mode", "mirror", "--direction", "rtl",
                         "--yes", "--allow-mass-delete")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertTrue(os.path.exists(os.path.join(self.L, "only-right.txt")))

    def test_mass_delete_guard(self):
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        run("sync", self.L, self.R, "--yes")
        code, _, err = run("sync", empty, self.R, "--yes")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("left side is empty", err)
        self.assertIn("--allow-mass-delete", err)
        self.assertTrue(os.path.exists(os.path.join(self.R, "a.txt")))
        code, _, _ = run("sync", empty, self.R, "--yes", "--allow-mass-delete")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual([f for f in os.listdir(self.R) if not f.startswith(".")], [])

    def test_scrub_and_repair(self):
        run("sync", self.L, self.R, "--yes")
        self.assertEqual(run("scrub", self.L, self.R)[0], cli.EXIT_OK)
        rot(os.path.join(self.R, "sub/b.bin"))
        code, out, _ = run("scrub", self.L, self.R, "--json")
        self.assertEqual(code, cli.EXIT_CORRUPT)
        self.assertEqual(json.loads(out)["corrupted"][0]["path"], "sub/b.bin")
        code, out, _ = run("scrub", self.L, self.R, "--repair")
        self.assertEqual(code, cli.EXIT_CORRUPT)          # corruption was found...
        self.assertIn("Repaired 1", out)                  # ...and repaired
        self.assertEqual(run("scrub", self.L, self.R)[0], cli.EXIT_OK)

    def test_cancel_returns_130(self):
        for i in range(20):
            write(self.L, f"many/{i}.bin", os.urandom(2000), time.time() - 100)
        n = {"c": 0}

        def cancel():
            n["c"] += 1
            return n["c"] > 40

        code, _, _ = run("sync", self.L, self.R, "--yes", cancel=cancel)
        self.assertEqual(code, cli.EXIT_CANCEL)
        leftovers = [f for dp, _, fs in os.walk(self.R) for f in fs if f.endswith("tmp")]
        self.assertEqual(leftovers, [])

    def test_errors(self):
        self.assertEqual(run("compare", self.L, "/nonexistent/x")[0], cli.EXIT_ERROR)
        self.assertEqual(run("compare", self.L, self.L)[0], cli.EXIT_ERROR)
        self.assertEqual(run("compare", self.L, os.path.join(self.L, "sub"))[0], cli.EXIT_ERROR)
        self.assertEqual(run("frobnicate")[0], cli.EXIT_ERROR)
        code, _, err = run("compare", self.L, "sftp://nobody@nowhere.invalid/x")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("No saved SFTP connection", err)

    def test_pairs(self):
        if os.path.exists(pairs.pairs_path()):
            os.remove(pairs.pairs_path())
        pairs.save(pairs.Pair("docs", Location("local", self.L), Location("local", self.R),
                              SyncMode.MIRROR))
        code, out, _ = run("pair", "list", "--json")
        self.assertEqual([p["name"] for p in json.loads(out)], ["docs"])
        self.assertEqual(run("pair", "run", "docs", "--yes")[0], cli.EXIT_OK)
        self.assertEqual(readb(os.path.join(self.R, "a.txt")), b"alpha")
        self.assertEqual(run("pair", "run", "nope", "--yes")[0], cli.EXIT_ERROR)

    def test_terminal_control_characters_are_escaped(self):
        write(self.L, "evil\x1b[2Jname.txt", b"x")
        code, out, _ = run("compare", self.L, self.R)
        self.assertNotIn("\x1b", out)

    def test_module_entry_point(self):
        env = dict(os.environ, PYTHONPATH=ROOT)
        p = subprocess.run([sys.executable, "-m", "bittwin", "compare", self.L, self.R],
                           capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("a.txt", p.stdout)
        p = subprocess.run([sys.executable, "-m", "bittwin", "--version"], capture_output=True,
                           text=True, env=env, timeout=60)   # never opens the window
        self.assertEqual(p.returncode, 0)
        self.assertIn("BitTwin", p.stdout)
        env.pop("DISPLAY", None)
        env.pop("WAYLAND_DISPLAY", None)
        env.pop("QT_QPA_PLATFORM", None)
        p = subprocess.run([sys.executable, "-m", "bittwin"], capture_output=True, text=True,
                           env=env, timeout=60)
        self.assertEqual(p.returncode, 2)       # no display, no command: usage
        self.assertIn("usage: bittwin", p.stderr)


@unittest.skipUnless(HAVE_SSH_KEYGEN, "ssh-keygen not installed")
class CliSFTPTests(unittest.TestCase):
    def test_sftp_side_uses_saved_connection_and_refuses_unknown_hosts(self):
        rig = RemoteRig()
        self.addCleanup(rig.close)
        write(rig.L, "x.txt", b"remote me", time.time() - 100)
        cfg = rig.cfg()
        saved = [cfg.public_dict()]
        url = f"sftp://tester@127.0.0.1:{rig.server.port}/data"
        if os.path.exists(known_hosts_path()):
            os.remove(known_hosts_path())
        from unittest import mock
        with mock.patch("bittwin.settings.saved_connections", return_value=saved), \
             mock.patch("bittwin.core.secrets.fill_in",
                        side_effect=lambda c: setattr(c, "passphrase", "pw")):
            code, _, err = run("compare", rig.L, url)
            self.assertEqual(code, cli.EXIT_ERROR)
            self.assertIn("never trusts a new server", err)
            rig.open().close()   # trusted once (as in the window)
            code, out, err = run("sync", rig.L, url, "--yes")
            self.assertEqual(code, cli.EXIT_OK, err)
            self.assertEqual(readb(os.path.join(rig.R, "x.txt")), b"remote me")
            self.assertEqual(run("verify", rig.L, url)[0], cli.EXIT_OK)


if __name__ == "__main__":
    unittest.main()
