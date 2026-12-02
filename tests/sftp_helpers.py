"""Helpers to run the engine against the in-process test SFTP server with a
custom (often deliberately faulty) server class."""

import os
import shutil
import subprocess
import tempfile

import test_engine  # noqa: F401  (temp XDG folders)

from bittwin.core.fs_sftp import (SFTPConfig, SFTPFS, UnknownHostKey, load_private_key,
                                  trust_host_key)
from sftp_server import TestSFTPServer, _SFTP

HAVE_SSH_KEYGEN = bool(shutil.which("ssh-keygen"))


class RemoteRig:
    """A temp folder with a key pair, a server root and a local folder.

    rig = RemoteRig(sftp_cls); rfs = rig.open(); ... rig.close()
    rig.L is the local folder, rig.R the folder served as /data."""

    def __init__(self, sftp_cls=_SFTP, prefix="bittwin-rig-", exec_mode=None,
                 max_sessions=None):
        self.tmp = tempfile.mkdtemp(prefix=prefix)
        self.key = os.path.join(self.tmp, "k")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "pw", "-f", self.key],
                       check=True)
        self.srv_root = os.path.join(self.tmp, "srv")
        self.R = os.path.join(self.srv_root, "data")
        self.L = os.path.join(self.tmp, "local")
        os.makedirs(self.R)
        os.makedirs(self.L)
        self.server = TestSFTPServer(self.srv_root, load_private_key(self.key, "pw"),
                                     sftp_cls=sftp_cls, exec_mode=exec_mode,
                                     max_sessions=max_sessions)
        self._open = []

    def cfg(self, path="/data"):
        return SFTPConfig("127.0.0.1", self.server.port, "tester", "key", self.key, "pw",
                          "", path)

    def open(self, path="/data"):
        try:
            fs = SFTPFS(self.cfg(path))
        except UnknownHostKey as e:
            trust_host_key(e.hostname, e.key)
            fs = SFTPFS(self.cfg(path))
        self._open.append(fs)
        return fs

    def close(self):
        for fs in self._open:
            fs.close()
        self.server.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)
