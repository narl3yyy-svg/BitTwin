"""SFTP fault injection: servers that lack extensions or fail at the worst
moment must never cost the user a file."""

import os
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_engine import readb, write  # noqa: E402

from paramiko.sftp import SFTP_FAILURE, SFTP_OP_UNSUPPORTED  # noqa: E402

from bittwin.core import session, sftp_compat  # noqa: E402
from bittwin.core.fs_local import LocalFS  # noqa: E402
from bittwin.core.fs_sftp import SFTPFS  # noqa: E402
from bittwin.core.model import ARCHIVE_DIR, TEMP_SUFFIX, Options, SyncMode  # noqa: E402
from sftp_helpers import HAVE_SSH_KEYGEN, RemoteRig  # noqa: E402
from sftp_server import OPENSSH_EXTENSIONS, _SFTP  # noqa: E402

NO_POSIX_RENAME = {k: v for k, v in OPENSSH_EXTENSIONS.items()
                   if k != "posix-rename@openssh.com"}


class _NoPosixRenameRenameFails(_SFTP):
    """No posix-rename, and renaming the new copy into place fails."""
    EXTENSIONS = NO_POSIX_RENAME

    def posix_rename(self, old, new):
        return SFTP_OP_UNSUPPORTED

    def rename(self, old, new):
        if old.endswith(TEMP_SUFFIX) and ".old" not in os.path.basename(old):
            return SFTP_FAILURE
        return super().rename(old, new)


class _NoPosixRename(_SFTP):
    """No posix-rename, plain rename works (and refuses to overwrite)."""
    EXTENSIONS = NO_POSIX_RENAME

    def posix_rename(self, old, new):
        return SFTP_OP_UNSUPPORTED


class _PosixRenameFails(_SFTP):
    """posix-rename is supported but fails with a real error (e.g. disk)."""

    def posix_rename(self, old, new):
        return SFTP_FAILURE


@unittest.skipUnless(HAVE_SSH_KEYGEN, "ssh-keygen not installed")
class ReplaceFallbackTests(unittest.TestCase):
    def _sync(self, cls):
        rig = RemoteRig(cls)
        self.addCleanup(rig.close)
        old = time.time() - 3600
        write(rig.L, "doc.txt", b"NEW version", old)
        write(rig.R, "doc.txt", b"original", old - 500)
        rfs = rig.open()
        lfs = LocalFS(rig.L)
        opts = Options(mode=SyncMode.MIRROR, archive=False)
        s = session.synchronize(lfs, rfs, opts, session.compare(lfs, rfs, opts))
        return rig, s

    def test_extensions_are_read(self):
        rig = RemoteRig()
        self.addCleanup(rig.close)
        rfs = rig.open()
        self.assertTrue(sftp_compat.has_extension(rfs.sftp, "posix-rename@openssh.com"))
        self.assertFalse(sftp_compat.has_extension(rfs.sftp, "no-such@example.com"))

    def test_failed_fallback_keeps_original(self):
        """Regression: the old fallback removed the destination first, so a
        failing rename (with the archive off) destroyed both copies."""
        rig, s = self._sync(_NoPosixRenameRenameFails)
        self.assertEqual(s.failed, 1)
        self.assertEqual(readb(os.path.join(rig.R, "doc.txt")), b"original")
        self.assertEqual(sorted(os.listdir(rig.R)), ["doc.txt"])  # no temp / aside left

    def test_fallback_replaces_without_posix_rename(self):
        rig, s = self._sync(_NoPosixRename)
        self.assertEqual(s.failed, 0, s.errors)
        self.assertEqual(readb(os.path.join(rig.R, "doc.txt")), b"NEW version")
        self.assertEqual(sorted(os.listdir(rig.R)), ["doc.txt"])

    def test_real_rename_error_is_not_worked_around(self):
        """Regression: any posix-rename error used to trigger remove + rename."""
        rig, s = self._sync(_PosixRenameFails)
        self.assertEqual(s.failed, 1)
        self.assertEqual(readb(os.path.join(rig.R, "doc.txt")), b"original")


NO_HARDLINK = {k: v for k, v in OPENSSH_EXTENSIONS.items() if k != "hardlink@openssh.com"}


class _NoHardlink(_SFTP):
    EXTENSIONS = NO_HARDLINK


@unittest.skipUnless(HAVE_SSH_KEYGEN, "ssh-keygen not installed")
class AtomicArchiveSFTPTests(unittest.TestCase):
    def _run(self, cls, crash):
        rig = RemoteRig(cls)
        self.addCleanup(rig.close)
        old = time.time() - 3600
        write(rig.L, "doc.txt", b"NEW version", old)
        write(rig.R, "doc.txt", b"original", old - 500)
        rfs, lfs = rig.open(), LocalFS(rig.L)
        opts = Options(mode=SyncMode.MIRROR, archive=True)
        items = session.compare(lfs, rfs, opts)
        orig = SFTPFS.replace

        def crashing(self_, src_rel, dst_rel):
            if crash and dst_rel == "doc.txt":
                raise RuntimeError("simulated crash before the rename")
            return orig(self_, src_rel, dst_rel)

        with mock.patch.object(SFTPFS, "replace", crashing):
            s = session.synchronize(lfs, rfs, opts, items)
        arch = [os.path.join(dp, f) for dp, _, fs in os.walk(os.path.join(rig.R, ARCHIVE_DIR))
                for f in fs if not f.endswith(TEMP_SUFFIX)]
        return rig, s, arch

    def test_crash_keeps_destination_with_hardlink(self):
        rig, s, arch = self._run(_SFTP, crash=True)
        self.assertEqual(s.failed, 1)
        self.assertEqual(readb(os.path.join(rig.R, "doc.txt")), b"original")

    def test_crash_keeps_destination_without_hardlink(self):
        rig, s, arch = self._run(_NoHardlink, crash=True)
        self.assertEqual(s.failed, 1)
        self.assertEqual(readb(os.path.join(rig.R, "doc.txt")), b"original")

    def test_hardlink_archive(self):
        rig, s, arch = self._run(_SFTP, crash=False)
        self.assertEqual(s.failed, 0, s.errors)
        self.assertEqual(readb(os.path.join(rig.R, "doc.txt")), b"NEW version")
        self.assertEqual([readb(a) for a in arch], [b"original"])
        with open(s.log_path, encoding="utf-8") as f:
            self.assertIn("(hard link)", f.read())

    def test_copy_archive_without_hardlink(self):
        rig, s, arch = self._run(_NoHardlink, crash=False)
        self.assertEqual(s.failed, 0, s.errors)
        self.assertEqual(readb(os.path.join(rig.R, "doc.txt")), b"NEW version")
        self.assertEqual([readb(a) for a in arch], [b"original"])
        with open(s.log_path, encoding="utf-8") as f:
            self.assertIn("(verified copy)", f.read())


if __name__ == "__main__":
    unittest.main()
