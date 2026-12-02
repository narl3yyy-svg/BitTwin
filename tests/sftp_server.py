"""A tiny in-process SFTP server (paramiko) serving a local folder.

Used only by the test suite so the SFTP backend can be tested end-to-end
without an external server. Accepts one public key.
"""

import hashlib
import os
import shlex
import socket
import threading
import time

import logging

import paramiko
from paramiko import SFTPAttributes, SFTPHandle, SFTPServer, SFTPServerInterface
from paramiko import Message
from paramiko.sftp import (CMD_EXTENDED, CMD_INIT, CMD_VERSION, SFTP_FAILURE, SFTP_OK,
                           SFTP_OP_UNSUPPORTED, SFTPError)

logging.getLogger("paramiko").setLevel(logging.CRITICAL)


class _Server(paramiko.ServerInterface):
    def __init__(self, allowed_key, username, root="/", exec_mode=None, max_sessions=None):
        self.max_sessions = max_sessions   # like OpenSSH's MaxSessions
        self.sessions = 0
        self.allowed_key = allowed_key
        self.username = username
        self.root = root
        # None: no shell (exec refused, like an sftp-only account)
        # "direct": dd iflag=direct works; "plain": dd fails (no O_DIRECT);
        # "lie": reports a wrong hash; "nosha": sha256sum missing
        self.exec_mode = exec_mode
        self.commands = []

    def check_channel_exec_request(self, channel, command):
        """Emulates only BitTwin's two hash commands - never runs a shell."""
        if self.exec_mode is None:
            return False
        cmd = command.decode() if isinstance(command, bytes) else command
        self.commands.append(cmd)
        threading.Thread(target=self._answer, args=(channel, cmd), daemon=True).start()
        return True

    def _answer(self, channel, cmd):
        # paramiko acknowledges the exec request only after this method's
        # caller returns; answering (and closing) before that confuses the client.
        time.sleep(0.05)
        out, err, rc = b"", b"", 0
        try:
            toks = shlex.split(cmd.replace("{", " ").replace("}", " ").replace(";", " "))
            if toks and toks[0] == "dd":
                path = [t for t in toks if t.startswith("if=")][0][3:]
                direct = True
            elif toks[:2] == ["sha256sum", "--"]:
                path, direct = toks[2], False
            else:
                raise ValueError("unexpected command")
            real = os.path.join(self.root, path.lstrip("/"))
            if self.exec_mode == "nosha":
                err, rc = b"sh: 1: sha256sum: not found\n", 127
            elif direct and self.exec_mode == "plain":
                err = b"dd: failed to open: Invalid argument\nBITTWIN-DD-FAILED\n"
                out = (hashlib.sha256(b"").hexdigest() + "  -\n0\n").encode()
            else:
                with open(real, "rb") as f:
                    data = f.read()
                digest = hashlib.sha256(data).hexdigest()
                if self.exec_mode == "lie":
                    digest = "0" * 64
                out = (f"{digest}  {'-' if direct else path}\n{len(data)}\n").encode()
        except Exception as exc:  # noqa: BLE001
            err, rc = str(exc).encode() + b"\n", 2
        try:
            if out:
                channel.sendall(out)
            if err:
                channel.sendall_stderr(err)
            channel.send_exit_status(rc)
        finally:
            channel.close()

    def check_auth_publickey(self, username, key):
        if username == self.username and key == self.allowed_key:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return "publickey"

    def check_channel_request(self, kind, chanid):
        if kind != "session":
            return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
        if self.max_sessions is not None and self.sessions >= self.max_sessions:
            return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
        self.sessions += 1
        return paramiko.OPEN_SUCCEEDED


class _Handle(SFTPHandle):
    def stat(self):
        try:
            return SFTPAttributes.from_stat(os.fstat(self.readfile.fileno()))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def chattr(self, attr):
        try:
            SFTPServer.set_file_attr(self.filename, attr)
            return SFTP_OK
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)


# What OpenSSH's sftp-server advertises (the subset BitTwin uses).
OPENSSH_EXTENSIONS = {
    "posix-rename@openssh.com": "1",
    "hardlink@openssh.com": "1",
    "fsync@openssh.com": "1",
}


class _ExtSFTPServer(SFTPServer):
    """paramiko's SFTP server, advertising and handling the OpenSSH extensions
    listed in the interface's EXTENSIONS (paramiko itself only advertises
    check-file)."""

    def _send_server_version(self):
        t, data = self._read_packet()
        if t != CMD_INIT:
            raise SFTPError("Incompatible sftp protocol")
        msg = Message()
        msg.add_int(3)
        for name, value in getattr(self.server, "EXTENSIONS", {}).items():
            msg.add_string(name)
            msg.add_string(value)
        self._send_packet(CMD_VERSION, msg)
        return 3

    def _process(self, t, request_number, msg):
        if t == CMD_EXTENDED:
            tag = msg.get_text()
            ext = getattr(self.server, "EXTENSIONS", {})
            if tag == "hardlink@openssh.com" and tag in ext:
                old, new = msg.get_text(), msg.get_text()
                self._send_status(request_number, self.server.hardlink(old, new))
                return
            if tag == "fsync@openssh.com" and tag in ext:
                handle = msg.get_binary()
                h = self.file_table.get(handle)
                if h is None:
                    self._send_status(request_number, SFTP_FAILURE, "Invalid handle")
                    return
                try:
                    h.writefile.flush()
                    os.fsync(h.writefile.fileno())
                except OSError as e:
                    self._send_status(request_number, SFTPServer.convert_errno(e.errno))
                    return
                self._send_status(request_number, SFTP_OK)
                return
            if tag == "posix-rename@openssh.com" and tag not in ext:
                self._send_status(request_number, SFTP_OP_UNSUPPORTED)
                return
            msg.rewind()
            msg.get_int()  # request number, already parsed by the caller
        super()._process(t, request_number, msg)


class _SFTP(SFTPServerInterface):
    ROOT = "/"
    EXTENSIONS = OPENSSH_EXTENSIONS

    def _real(self, path):
        return os.path.join(self.ROOT, self.canonicalize(path).lstrip("/"))

    def canonicalize(self, path):
        return os.path.normpath("/" + path).replace("//", "/")

    def list_folder(self, path):
        real = self._real(path)
        try:
            out = []
            for name in os.listdir(real):
                a = SFTPAttributes.from_stat(os.lstat(os.path.join(real, name)))
                a.filename = name
                out.append(a)
            return out
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def stat(self, path):
        try:
            return SFTPAttributes.from_stat(os.stat(self._real(path)))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def lstat(self, path):
        try:
            return SFTPAttributes.from_stat(os.lstat(self._real(path)))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def open(self, path, flags, attr):
        real = self._real(path)
        try:
            fd = os.open(real, flags | getattr(os, "O_BINARY", 0), 0o600)
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        if (flags & os.O_CREAT) and attr is not None:
            attr._flags &= ~attr.FLAG_PERMISSIONS
            SFTPServer.set_file_attr(real, attr)
        if flags & os.O_WRONLY:
            mode = "ab" if flags & os.O_APPEND else "wb"
        elif flags & os.O_RDWR:
            mode = "a+b" if flags & os.O_APPEND else "r+b"
        else:
            mode = "rb"
        try:
            f = os.fdopen(fd, mode)
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        h = _Handle(flags)
        h.filename = real
        h.readfile = f
        h.writefile = f
        return h

    def remove(self, path):
        try:
            os.remove(self._real(path))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return SFTP_OK

    def rename(self, old, new):
        if os.path.exists(self._real(new)):
            return SFTP_FAILURE
        try:
            os.rename(self._real(old), self._real(new))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return SFTP_OK

    def posix_rename(self, old, new):
        try:
            os.replace(self._real(old), self._real(new))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return SFTP_OK

    def hardlink(self, old, new):
        try:
            os.link(self._real(old), self._real(new))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return SFTP_OK

    def mkdir(self, path, attr):
        try:
            os.mkdir(self._real(path))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return SFTP_OK

    def rmdir(self, path):
        try:
            os.rmdir(self._real(path))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return SFTP_OK

    def chattr(self, path, attr):
        try:
            SFTPServer.set_file_attr(self._real(path), attr)
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return SFTP_OK


class TestSFTPServer:
    def __init__(self, root, client_pubkey, username="tester", sftp_cls=None, exec_mode=None,
                 max_sessions=None):
        self.root = root
        self.exec_mode = exec_mode
        self.max_sessions = max_sessions
        self.handlers = []
        self.sftp_cls = sftp_cls or _SFTP
        self.host_key = paramiko.RSAKey.generate(2048)
        self.client_pubkey = client_pubkey
        self.username = username
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(10)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        self._transports = []
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        t = paramiko.Transport(conn)
        t.add_server_key(self.host_key)
        root = self.root

        class Bound(self.sftp_cls):
            ROOT = root

        t.set_subsystem_handler("sftp", _ExtSFTPServer, Bound)
        self._transports.append(t)
        try:
            handler = _Server(self.client_pubkey, self.username, root, self.exec_mode,
                              self.max_sessions)
            self.handlers.append(handler)
            t.start_server(server=handler)
        except (paramiko.SSHException, EOFError, OSError):
            t.close()  # client hung up (e.g. rejected our host key)

    def stop(self):
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass
        for t in self._transports:
            t.close()
