"""The only place BitTwin touches Paramiko's private SFTP API.

Paramiko has no public API for a few things BitTwin needs: the SFTP status
code behind an error, the extensions a server advertises, waiting for
pipelined writes, and OpenSSH extension requests (fsync, statvfs, hardlink).
Everything that relies on Paramiko internals lives here, each with a
documented fallback, so a Paramiko upgrade can only break this one module.
It is exercised by the test suite on Paramiko 2.x (Ubuntu 24.04) and 4.x
(Ubuntu 26.04) in CI.
"""

from __future__ import annotations

import struct
from typing import Optional

import paramiko
from paramiko.sftp import (CMD_EXTENDED, CMD_EXTENDED_REPLY, CMD_SETSTAT, CMD_VERSION,
                           SFTP_FAILURE, SFTP_OP_UNSUPPORTED)

__all__ = ["CompatSFTPClient", "open_sftp", "status_code", "is_unsupported",
           "has_extension", "extended", "wait_for_writes", "setstat", "fsync",
           "SFTP_FAILURE", "SFTP_OP_UNSUPPORTED"]


def _parse_extensions(data: bytes) -> dict[str, bytes]:
    """The name/data string pairs that follow the version number in
    SSH_FXP_VERSION. Malformed trailing data is ignored."""
    out: dict[str, bytes] = {}
    pos = 0
    try:
        while pos + 4 <= len(data):
            (n,) = struct.unpack(">I", data[pos:pos + 4])
            name = data[pos + 4:pos + 4 + n]
            pos += 4 + n
            (m,) = struct.unpack(">I", data[pos:pos + 4])
            value = data[pos + 4:pos + 4 + m]
            pos += 4 + m
            if len(name) != n or len(value) != m:
                break
            out[name.decode("utf-8", "replace")] = value
    except struct.error:
        pass
    return out


class CompatSFTPClient(paramiko.SFTPClient):
    """SFTPClient that remembers the server's extensions and attaches the SFTP
    status code to errors (as ``exc.sftp_code``)."""

    # None = unknown (e.g. a future Paramiko that no longer reads the VERSION
    # packet through _read_packet); callers must then treat every extension as
    # "maybe supported" and rely on the status code instead.
    server_extensions: Optional[dict] = None

    def _read_packet(self):
        t, data = super()._read_packet()
        if t == CMD_VERSION and self.server_extensions is None:
            try:
                self.server_extensions = _parse_extensions(bytes(data[4:]))
            except Exception:
                self.server_extensions = None
        return t, data

    def _convert_status(self, msg):
        # Peek at the status code without consuming it (Message.packet is the
        # BytesIO the message is parsed from; the request id is already read).
        code = None
        try:
            pos = msg.packet.tell()
            code = msg.get_int()
            msg.packet.seek(pos)
        except Exception:
            code = None
        try:
            super()._convert_status(msg)
        except (IOError, EOFError) as exc:
            try:
                exc.sftp_code = code
            except Exception:
                pass
            raise


def open_sftp(client: paramiko.SSHClient) -> paramiko.SFTPClient:
    """Open the SFTP channel with CompatSFTPClient; falls back to Paramiko's
    own client (then status codes and extensions are simply unknown)."""
    transport = client.get_transport()
    try:
        sftp = CompatSFTPClient.from_transport(transport)
        if sftp is not None:
            return sftp
    except paramiko.SSHException:
        raise
    except Exception:
        pass
    return client.open_sftp()


def status_code(exc: BaseException) -> Optional[int]:
    """SFTP status code of a failed request, or None if not known."""
    return getattr(exc, "sftp_code", None)


def has_extension(sftp, name: str) -> Optional[bool]:
    """True/False if the server's advertised extensions are known, else None."""
    ext = getattr(sftp, "server_extensions", None)
    if ext is None:
        return None
    return name in ext


def is_unsupported(sftp, exc: BaseException, extension: str) -> bool:
    """Does this error really mean "the server does not implement it"?

    Only SSH_FX_OP_UNSUPPORTED, or a failure of an extension the server never
    advertised, count. Every other error (permissions, disk full, I/O error...)
    is a real failure that must be reported, not worked around."""
    code = status_code(exc)
    if code == SFTP_OP_UNSUPPORTED:
        return True
    return has_extension(sftp, extension) is False


def extended(sftp, name: str, *args):
    """Send an SSH_FXP_EXTENDED request. Returns the reply Message for an
    EXTENDED_REPLY, None for a plain OK status; raises IOError on failure.
    Uses the private SFTPClient._request (present in Paramiko 2.x - 4.x)."""
    t, msg = sftp._request(CMD_EXTENDED, name, *args)
    return msg if t == CMD_EXTENDED_REPLY else None


def fsync(sftp, f) -> None:
    """Ask the server to fsync an open file (fsync@openssh.com). Raises
    IOError like any request; callers decide whether "unsupported" is OK.
    SFTPFile.handle is the protocol handle (an attribute Paramiko sets in
    2.x - 4.x but does not document)."""
    extended(sftp, "fsync@openssh.com", f.handle)


def wait_for_writes(sftp, f) -> None:
    """Block until every pipelined write on f is acknowledged (and raise the
    first write error). Uses the private SFTPClient._finish_responses; the
    fallback (f.stat() round trip after flush) is ordered after all writes on
    the same channel, so it also waits for them, but may not surface an error
    as precisely."""
    fin = getattr(sftp, "_finish_responses", None)
    if fin is not None:
        fin(f)
    else:
        f.stat()


def setstat(sftp, path: str, mode: Optional[int], mtime: int) -> None:
    """Set permissions and access/modification time in one request.

    Uses the private SFTPClient._request with SSH_FXP_SETSTAT (what
    chmod() and utime() each send separately). If that fails - e.g. a
    server or filesystem that refuses permissions - only the time is set
    (with the public utime()), which must succeed."""
    if mode is not None:
        attr = paramiko.SFTPAttributes()
        attr.st_mode = mode & 0o7777
        attr.st_atime = attr.st_mtime = int(mtime)
        try:
            sftp._request(CMD_SETSTAT, path, attr)
            return
        except (IOError, AttributeError):
            pass
    sftp.utime(path, (int(mtime), int(mtime)))
