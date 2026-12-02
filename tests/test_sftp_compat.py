"""bittwin/core/sftp_compat.py is the only code that uses Paramiko's private
SFTP API. These tests pin down its behaviour and its fallbacks; CI runs them
on Paramiko 2.x (Ubuntu 24.04) and 4.x (Ubuntu 26.04)."""

import errno
import os
import struct
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import paramiko  # noqa: E402
from paramiko.sftp import SFTP_FAILURE, SFTP_NO_SUCH_FILE, SFTP_OP_UNSUPPORTED  # noqa: E402

from bittwin.core import sftp_compat  # noqa: E402
from sftp_helpers import HAVE_SSH_KEYGEN, RemoteRig  # noqa: E402


def pairs(*kv):
    out = b""
    for s in kv:
        b = s.encode()
        out += struct.pack(">I", len(b)) + b
    return out


class ParseTests(unittest.TestCase):
    def test_extensions(self):
        self.assertEqual(sftp_compat._parse_extensions(pairs("a@x", "1", "b@x", "2")),
                         {"a@x": b"1", "b@x": b"2"})
        self.assertEqual(sftp_compat._parse_extensions(b""), {})
        # truncated / garbage: what parses cleanly is kept, nothing raises
        self.assertEqual(sftp_compat._parse_extensions(pairs("a@x", "1") + b"\x00\x00\x00\x09ab"),
                         {"a@x": b"1"})

    def test_is_unsupported(self):
        class S:
            server_extensions = {"posix-rename@openssh.com": b"1"}
        e = IOError("x")
        e.sftp_code = SFTP_OP_UNSUPPORTED
        self.assertTrue(sftp_compat.is_unsupported(S, e, "posix-rename@openssh.com"))
        e.sftp_code = SFTP_FAILURE
        self.assertFalse(sftp_compat.is_unsupported(S, e, "posix-rename@openssh.com"))
        self.assertTrue(sftp_compat.is_unsupported(S, e, "hardlink@openssh.com"))

        class Unknown:
            server_extensions = None
        self.assertFalse(sftp_compat.is_unsupported(Unknown, e, "hardlink@openssh.com"))
        self.assertFalse(sftp_compat.is_unsupported(Unknown, IOError("no code"), "x"))

    def test_wait_for_writes_fallback(self):
        f = mock.Mock()
        sftp_compat.wait_for_writes(object(), f)  # no _finish_responses: fstat round trip
        f.stat.assert_called_once()


@unittest.skipUnless(HAVE_SSH_KEYGEN, "ssh-keygen not installed")
class LiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rig = RemoteRig()
        cls.fs = cls.rig.open()

    @classmethod
    def tearDownClass(cls):
        cls.rig.close()

    def test_client_class_and_extensions(self):
        self.assertIsInstance(self.fs.sftp, sftp_compat.CompatSFTPClient)
        self.assertTrue(sftp_compat.has_extension(self.fs.sftp, "posix-rename@openssh.com"))

    def test_status_code_is_attached_and_errno_kept(self):
        with self.assertRaises(FileNotFoundError) as cm:
            self.fs.sftp.stat("/data/does-not-exist")
        self.assertEqual(sftp_compat.status_code(cm.exception), SFTP_NO_SUCH_FILE)
        self.assertEqual(cm.exception.errno, errno.ENOENT)

    def test_unknown_extension_request(self):
        with self.assertRaises(IOError) as cm:
            sftp_compat.extended(self.fs.sftp, "nonsense@example.com", "x")
        self.assertEqual(sftp_compat.status_code(cm.exception), SFTP_OP_UNSUPPORTED)

    def test_setstat_one_request(self):
        p = os.path.join(self.rig.R, "s.txt")
        with open(p, "wb") as f:
            f.write(b"x")
        sftp_compat.setstat(self.fs.sftp, "/data/s.txt", 0o640, 1_500_000_000)
        st = os.stat(p)
        self.assertEqual((st.st_mode & 0o777, int(st.st_mtime)), (0o640, 1_500_000_000))

    def test_fallback_to_plain_client(self):
        with mock.patch.object(sftp_compat.CompatSFTPClient, "from_transport",
                               side_effect=TypeError("changed in a future Paramiko")):
            plain = sftp_compat.open_sftp(self.fs.client)
        try:
            self.assertNotIsInstance(plain, sftp_compat.CompatSFTPClient)
            self.assertIsInstance(plain, paramiko.SFTPClient)
            self.assertIsNone(sftp_compat.has_extension(plain, "posix-rename@openssh.com"))
        finally:
            plain.close()

    def test_free_space_without_statvfs(self):
        self.assertIsNone(self.fs.free_space())  # test server lacks statvfs: no crash


if __name__ == "__main__":
    unittest.main()
