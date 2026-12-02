"""The .deb build (tools/build-deb.sh) produces a correct package."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bittwin  # noqa: E402


@unittest.skipUnless(shutil.which("dpkg-deb") and shutil.which("git")
                     and os.path.isdir(os.path.join(ROOT, ".git")), "needs dpkg-deb and a git checkout")
class DebTests(unittest.TestCase):
    def test_build(self):
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out)
        subprocess.run(["bash", os.path.join(ROOT, "tools", "build-deb.sh"), out], check=True,
                       capture_output=True, cwd=ROOT, timeout=120)
        deb = os.path.join(out, f"bittwin_{bittwin.__version__}_all.deb")
        info = subprocess.run(["dpkg-deb", "-f", deb], capture_output=True, text=True,
                              check=True).stdout
        self.assertIn("Package: bittwin", info)
        self.assertIn("Architecture: all", info)
        self.assertIn("python3-paramiko", info)
        self.assertNotIn("pip", info)
        files = subprocess.run(["dpkg-deb", "-c", deb], capture_output=True, text=True,
                               check=True).stdout
        for must in ("./usr/bin/bittwin", "./usr/share/bittwin/bittwin/cli.py",
                     "./usr/share/bittwin/assets/bittwin.svg",
                     "./usr/share/applications/bittwin.desktop", "root/root"):
            self.assertIn(must, files)
        self.assertNotIn("__pycache__", files)
        self.assertNotIn("tests/", files)
        x = os.path.join(out, "x")
        subprocess.run(["dpkg-deb", "-x", deb, x], check=True)
        env = dict(os.environ, PYTHONPATH=os.path.join(x, "usr/share/bittwin"))
        p = subprocess.run([sys.executable, "-m", "bittwin", "--version"], env=env,
                           capture_output=True, text=True, timeout=60, cwd=out)
        self.assertEqual(p.stdout.strip(), f"BitTwin {bittwin.__version__}")
        with open(os.path.join(x, "usr/share/applications/bittwin.desktop")) as f:
            self.assertIn("Exec=/usr/bin/bittwin %F", f.read())
        self.assertEqual(os.stat(os.path.join(x, "usr/bin/bittwin")).st_mode & 0o777, 0o755)


if __name__ == "__main__":
    unittest.main()
