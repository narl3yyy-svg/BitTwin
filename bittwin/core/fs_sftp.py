"""SFTP backend (remote servers / cloud drives over SSH)."""

from __future__ import annotations

import base64
import hashlib
import os
import posixpath
import re
import secrets as _secrets
import shlex
import socket
import stat
import threading
from dataclasses import dataclass
from typing import BinaryIO, Callable, Optional

import paramiko

from . import sftp_compat
from .fs_local import (CHUNK, ancestors, is_excluded, is_safe_name, join_rel, temp_name_for,
                       validate_rel)
from .model import TEMP_SUFFIX, Cancelled, Entry, FSCaps, LinkUnsupported, UnsafePath

ProgressCB = Optional[Callable[[int], None]]
CancelCB = Optional[Callable[[], bool]]


def config_dir() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    from .log import private_dir
    return private_dir(os.path.join(base, "BitTwin"))


def known_hosts_path() -> str:
    return os.path.join(config_dir(), "known_hosts")


def fingerprint(key: paramiko.PKey) -> str:
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


class UnknownHostKey(Exception):
    """Raised on first contact with a server so the user can confirm it."""

    def __init__(self, hostname: str, key: paramiko.PKey):
        self.hostname = hostname
        self.key = key
        self.key_type = key.get_name()
        self.fingerprint = fingerprint(key)
        super().__init__(f"Unknown host key for {hostname}: {self.fingerprint}")


class HostKeyChanged(Exception):
    pass


class _AskPolicy(paramiko.MissingHostKeyPolicy):
    def missing_host_key(self, client, hostname, key):
        raise UnknownHostKey(hostname, key)


def trust_host_key(hostname: str, key: paramiko.PKey) -> None:
    hk = paramiko.HostKeys()
    path = known_hosts_path()
    if os.path.exists(path):
        hk.load(path)
    hk.add(hostname, key.get_name(), key)
    hk.save(path)
    os.chmod(path, 0o600)


@dataclass
class SFTPConfig:
    host: str
    port: int = 22
    username: str = ""
    auth: str = "key"           # "key" or "password"
    key_path: str = ""
    passphrase: str = ""        # unlocks the private key; never written by BitTwin
    password: str = ""          # only for auth == "password"; never written by BitTwin
    remote_path: str = "/"
    remember_secret: bool = False  # passphrase/password kept in KDE Wallet / keyring

    @property
    def label(self) -> str:
        port = "" if self.port == 22 else f":{self.port}"
        return f"sftp://{self.username}@{self.host}{port}{self.remote_path}"

    def public_dict(self) -> dict:
        """Everything except secrets, for saving the connection."""
        return {"host": self.host, "port": self.port, "username": self.username,
                "auth": self.auth, "key_path": self.key_path,
                "remote_path": self.remote_path, "remember_secret": self.remember_secret}


def load_private_key(path: str, passphrase: str) -> paramiko.PKey:
    path = os.path.expanduser(path)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Private key file not found: {path}")
    if getattr(paramiko.PKey, "from_path", None) is not None:  # Paramiko 3.2+
        try:
            return paramiko.PKey.from_path(path, passphrase.encode() if passphrase else None)
        except (paramiko.PasswordRequiredException, TypeError) as exc:
            raise PermissionError("This private key is protected - enter its passphrase.") from exc
        except paramiko.SSHException as exc:
            msg = str(exc).lower()
            if "passphrase" in msg or "decrypt" in msg or "padding" in msg:
                raise PermissionError("Wrong passphrase for the private key.") from exc
            raise ValueError(f"Could not read private key: {exc}") from exc
        except ValueError as exc:
            raise PermissionError("Wrong passphrase for the private key.") from exc
    # Older Paramiko: try each key type in turn.
    last: Exception | None = None
    for cls in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
        try:
            return cls.from_private_key_file(path, password=passphrase or None)
        except paramiko.PasswordRequiredException as exc:
            raise PermissionError("This private key is protected - enter its passphrase.") from exc
        except (paramiko.SSHException, ValueError) as exc:
            last = exc
    if passphrase:
        raise PermissionError("Wrong passphrase for the private key (or unsupported key type).")
    raise ValueError(f"Could not read private key: {last}")


def connect(cfg: SFTPConfig, timeout: float = 15.0) -> tuple[paramiko.SSHClient, paramiko.SFTPClient]:
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    kh = known_hosts_path()
    if os.path.exists(kh):
        client.load_host_keys(kh)
    client.set_missing_host_key_policy(_AskPolicy())

    kwargs = dict(hostname=cfg.host, port=int(cfg.port), username=cfg.username,
                  timeout=timeout, banner_timeout=timeout, auth_timeout=timeout,
                  allow_agent=False, look_for_keys=False)
    if cfg.auth == "key":
        kwargs["pkey"] = load_private_key(cfg.key_path, cfg.passphrase)
    else:
        kwargs["password"] = cfg.password
    try:
        client.connect(**kwargs)
    except UnknownHostKey:
        client.close()
        raise
    except paramiko.BadHostKeyException as exc:
        client.close()
        raise HostKeyChanged(
            f"WARNING: the host key for {cfg.host} has CHANGED.\n"
            f"Expected {fingerprint(exc.expected_key)}, got {fingerprint(exc.key)}.\n"
            "This could mean someone is intercepting the connection. "
            "BitTwin refuses to connect.") from exc
    except paramiko.AuthenticationException as exc:
        client.close()
        raise PermissionError(f"Authentication failed for {cfg.username}@{cfg.host}.") from exc
    except (socket.timeout, TimeoutError) as exc:
        client.close()
        raise ConnectionError(f"Connection to {cfg.host}:{cfg.port} timed out.") from exc
    except (socket.gaierror, OSError, paramiko.SSHException) as exc:
        client.close()
        raise ConnectionError(f"Could not connect to {cfg.host}:{cfg.port}: {exc}") from exc
    transport = client.get_transport()
    if transport:
        transport.set_keepalive(30)
        try:
            # SFTP requests are small and latency-bound; don't let Nagle's
            # algorithm hold them back (Paramiko does not set this itself).
            transport.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except (OSError, AttributeError):
            pass
    sftp = sftp_compat.open_sftp(client)
    return client, sftp


class _Transient(Exception):
    pass


class SFTPFS:
    kind = "sftp"
    # Paramiko's read(n) only returns fewer than n bytes at end of file, so a
    # short read needs no extra round trip to confirm EOF.
    short_read_is_eof = True

    def __init__(self, cfg: SFTPConfig):
        self.cfg = cfg
        self.rejected: list[str] = []      # unsafe names sent by the server
        self._safe_dirs: set[str] = set()
        self._caps: Optional[FSCaps] = None
        self._tls = threading.local()
        self._idle: list = []             # extra SFTP channels for worker threads
        self._busy: list = []
        self._chan_lock = threading.Lock()
        # Optional "hash on the server" (Settings; off by default). None until
        # tried, then True/False; _direct_ok: does dd iflag=direct work there.
        self.server_hash = False
        self._server_hash_ok: Optional[bool] = None
        self._direct_ok: Optional[bool] = None
        self.client, self._main = connect(cfg)
        root = cfg.remote_path or "."
        try:
            self.root = self.sftp.normalize(root)
        except IOError as exc:
            self.close()
            raise FileNotFoundError(f"Remote folder does not exist: {root}") from exc

    # ------------------------------------------------------------ channels
    @property
    def sftp(self):
        """This thread's SFTP channel. Paramiko's SFTPClient must not be used
        from several threads at once, so parallel workers each open their
        own channel over the same SSH connection (open_worker_channel)."""
        return getattr(self._tls, "sftp", None) or self._main

    def prepare_workers(self, n: int) -> int:
        """Open up to n extra SFTP channels for parallel workers and return
        how many are available. OpenSSH allows 10 sessions per connection by
        default (MaxSessions), so a server may refuse some; the caller then
        uses fewer workers."""
        with self._chan_lock:
            while len(self._idle) + len(self._busy) < n:
                try:
                    self._idle.append(sftp_compat.open_sftp(self.client))
                except Exception:
                    break
            return len(self._idle) + len(self._busy)

    def open_worker_channel(self) -> None:
        """Bind one of the prepared channels to the calling thread."""
        if getattr(self._tls, "sftp", None) is not None:
            return
        with self._chan_lock:
            if not self._idle:
                raise ConnectionError("No free SFTP channel for this worker")
            chan = self._idle.pop()
            self._busy.append(chan)
        self._tls.sftp = chan

    def release_worker_channel(self) -> None:
        chan = getattr(self._tls, "sftp", None)
        if chan is None:
            return
        self._tls.sftp = None
        with self._chan_lock:
            if chan in self._busy:
                self._busy.remove(chan)
                self._idle.append(chan)

    def release_all_workers(self) -> None:
        """After a parallel phase: every channel is free again."""
        with self._chan_lock:
            self._idle.extend(self._busy)
            self._busy.clear()

    @property
    def _channels(self) -> list:
        return self._idle + self._busy

    @property
    def display(self) -> str:
        return self.cfg.label

    @property
    def uri(self) -> str:
        return f"sftp://{self.cfg.username}@{self.cfg.host}:{self.cfg.port}{self.root}"

    @property
    def identity(self) -> str:
        return self.uri

    def _p(self, rel: str) -> str:
        validate_rel(rel)
        return posixpath.join(self.root, rel) if rel else self.root

    def _guard(self, rel: str) -> None:
        """No folder on the way to rel may be a symbolic link on the server."""
        validate_rel(rel)
        for d in ancestors(rel):
            if d in self._safe_dirs:
                continue
            try:
                a = self.sftp.lstat(posixpath.join(self.root, d))
            except IOError:
                return
            if stat.S_ISLNK(a.st_mode or 0):
                raise UnsafePath(f"Refusing to write through the remote symbolic link '{d}'")
            if not stat.S_ISDIR(a.st_mode or 0):
                return
            self._safe_dirs.add(d)

    def fs_capabilities(self) -> FSCaps:
        """Probe the server once: assume case-sensitive unless a hidden probe
        file is also found under its upper-case name. A second probe with a
        ':' in the name tells whether Windows name rules apply. Probe files
        are removed straight away; on a read-only folder nothing is written
        and the normal (case-sensitive) rules are assumed."""
        if self._caps is not None:
            return self._caps
        tag = _secrets.token_hex(4)
        probe = self._p(f".bittwin-case-{tag}{TEMP_SUFFIX}")
        odd = self._p(f".bittwin-name-{tag}:x{TEMP_SUFFIX}")
        ci = restricted = False
        try:
            self.sftp.open(probe, "w").close()
        except IOError:
            self._caps = FSCaps(False, False, "sftp")
            return self._caps
        try:
            try:
                self.sftp.lstat(posixpath.join(posixpath.dirname(probe),
                                               posixpath.basename(probe).upper()))
                ci = True
            except IOError:
                ci = False
            try:
                self.sftp.open(odd, "w").close()
                self.sftp.remove(odd)
            except IOError:
                restricted = True
        finally:
            try:
                self.sftp.remove(probe)
            except IOError:
                pass
        self._caps = FSCaps(ci, restricted, "sftp")
        return self._caps

    def check_root(self) -> None:
        try:
            st = self.sftp.stat(self.root)
        except IOError as exc:
            raise FileNotFoundError(f"Remote folder does not exist: {self.root}") from exc
        if not stat.S_ISDIR(st.st_mode or 0):
            raise NotADirectoryError(f"Remote path is not a folder: {self.root}")

    def free_space(self) -> Optional[int]:
        try:
            msg = sftp_compat.extended(self.sftp, "statvfs@openssh.com", self.root)
            if msg is None:
                return None
            msg.get_int64()            # f_bsize
            frsize = msg.get_int64()   # f_frsize
            msg.get_int64()            # f_blocks
            msg.get_int64()            # f_bfree
            bavail = msg.get_int64()
            return bavail * frsize
        except Exception:
            return None

    def close(self) -> None:
        for chan in self._channels + [self._main]:
            try:
                chan.close()
            except Exception:
                pass
        try:
            self.client.close()
        except Exception:
            pass

    # ----------------------------------------------------------------- scan
    def scan(self, excludes: list[str], cancel: CancelCB = None,
             progress: Optional[Callable[[str], None]] = None,
             start: str = "") -> dict[str, Entry]:
        """Walk the tree below `start` (default: the root). Paths are root-relative."""
        self.check_root()
        result: dict[str, Entry] = {}
        stack = [start]
        while stack:
            parent = stack.pop()
            if cancel and cancel():
                raise Cancelled()
            if progress:
                progress(parent)
            try:
                items = self.sftp.listdir_attr(self._p(parent))
            except IOError as exc:
                raise OSError(f"Cannot read remote folder '{self._p(parent)}': {exc}") from exc
            for a in items:
                name = a.filename
                if name in (".", ".."):
                    continue
                if not is_safe_name(name):
                    # A well-behaved server never sends these; a malicious one could
                    # use them to make BitTwin write outside the chosen folder.
                    self.rejected.append(join_rel(parent, repr(name)))
                    continue
                rel = join_rel(parent, name)
                if is_excluded(rel, name, excludes):
                    continue
                mode = a.st_mode or 0
                mtime = float(a.st_mtime or 0)
                if stat.S_ISLNK(mode):
                    result[rel] = Entry(rel, False, 0, mtime, 0, is_link=True)
                elif stat.S_ISDIR(mode):
                    result[rel] = Entry(rel, True, 0, mtime, stat.S_IMODE(mode))
                    stack.append(rel)
                elif stat.S_ISREG(mode):
                    result[rel] = Entry(rel, False, a.st_size or 0, mtime, stat.S_IMODE(mode))
        return result

    def stat(self, rel: str) -> Optional[Entry]:
        try:
            a = self.sftp.lstat(self._p(rel))
        except FileNotFoundError:
            return None
        except IOError:
            return None
        mode = a.st_mode or 0
        return Entry(rel, stat.S_ISDIR(mode), a.st_size or 0, float(a.st_mtime or 0),
                     stat.S_IMODE(mode), is_link=stat.S_ISLNK(mode))

    # ------------------------------------------------------------ reading
    def open_read(self, rel: str, size: Optional[int] = None) -> BinaryIO:
        """Open for reading with pipelined read-ahead. With a known size the
        read-ahead starts without an extra stat round trip."""
        f = self.sftp.open(self._p(rel), "rb", bufsize=CHUNK)
        try:
            if size is not None:
                f.prefetch(size)
            else:
                f.prefetch()
        except Exception:
            pass
        return f

    def hash_file(self, rel: str, uncached: bool = True, progress: ProgressCB = None,
                  cancel: CancelCB = None, size: Optional[int] = None) -> tuple[str, int]:
        """SHA-256 of the remote file, read back over the wire.

        `uncached` cannot be honoured over plain SFTP: the server usually
        answers from its page cache, so this proves what the server holds in
        memory / received, not what is on its disk. With server_hash on, the
        server computes the hash itself (bypassing its cache where it can);
        see server_hash_file."""
        if self.server_hash and self._server_hash_ok is not False:
            got = self.server_hash_file(rel, cancel)
            if got is not None:
                if progress:
                    progress(got[1])
                return got
        h = hashlib.sha256()
        total = 0
        with self.open_read(rel, size) as f:
            while True:
                if cancel and cancel():
                    raise Cancelled()
                buf = f.read(CHUNK)
                if not buf:
                    break
                h.update(buf)
                total += len(buf)
                if progress:
                    progress(len(buf))
                if len(buf) < CHUNK:
                    break  # end of file (see short_read_is_eof)
        return h.hexdigest(), total

    # ------------------------------------------------------- server hashing
    _HASH_RE = re.compile(r"^\\?([0-9a-f]{64})\s")

    def _exec(self, cmd: str, cancel: CancelCB) -> tuple[int, str, str]:
        """Run one command on the server (needs shell access). Returns
        (exit status, stdout, stderr)."""
        try:
            chan = self.client.get_transport().open_session(timeout=30)
        except Exception as exc:
            # e.g. the server's session limit is reached right now: not a
            # reason to give up on server hashing for good.
            raise _Transient() from exc
        try:
            chan.settimeout(0.5)
            # Only the two fixed commands built in server_hash_file are sent; the
            # one variable part, the path, is validated and shlex.quote()d.
            chan.exec_command(cmd)  # nosec B601
            out, err = bytearray(), bytearray()
            while True:
                if cancel and cancel():
                    raise Cancelled()
                try:
                    data = chan.recv(65536)
                except socket.timeout:
                    data = None
                while chan.recv_stderr_ready():
                    err += chan.recv_stderr(65536)
                if data == b"":
                    break          # stdout closed
                if data:
                    out += data
            while chan.recv_stderr_ready():
                err += chan.recv_stderr(65536)
            return (chan.recv_exit_status(), out.decode("utf-8", "replace"),
                    err.decode("utf-8", "replace"))
        finally:
            chan.close()

    def server_hash_file(self, rel: str, cancel: CancelCB = None) -> Optional[tuple[str, int]]:
        """SHA-256 and size computed by the server with sha256sum, reading
        with O_DIRECT (dd iflag=direct) where the server's filesystem allows,
        so the hash comes from its disk rather than its cache. Returns None
        (caller falls back to reading the file back) if the server offers no
        shell or no sha256sum.

        Trust: the result is whatever the server says. A compromised server
        could report the expected hash for wrong data; reading back over
        SFTP checks the bytes yourself. That is why this is off by default.
        The path is validated (no '..', NUL, ...) and quoted with shlex.quote
        for the POSIX shell."""
        q = shlex.quote(self._p(rel))
        attempts = []
        if self._direct_ok is not False:
            attempts.append(("direct", f"{{ dd if={q} iflag=direct bs=1M status=none "
                                       f"|| echo BITTWIN-DD-FAILED >&2; }} | sha256sum "
                                       f"&& wc -c < {q}"))
        attempts.append(("plain", f"sha256sum -- {q} && wc -c < {q}"))
        for kind, cmd in attempts:
            try:
                rc, out, err = self._exec(cmd, cancel)
            except Cancelled:
                raise
            except _Transient:
                return None               # read back this one file instead
            except Exception:
                self._server_hash_ok = False
                return None
            if kind == "direct" and "BITTWIN-DD-FAILED" in err:
                self._direct_ok = False   # e.g. tmpfs/ZFS: no O_DIRECT; use plain
                continue
            lines = out.splitlines()
            m = self._HASH_RE.match(lines[0] + " ") if lines else None
            if rc != 0 or m is None or len(lines) < 2 or not lines[1].strip().isdigit():
                if kind == "direct":
                    self._direct_ok = False
                    continue
                self._server_hash_ok = False
                return None
            if kind == "direct":
                self._direct_ok = True
            self._server_hash_ok = True
            return m.group(1), int(lines[1].strip())
        self._server_hash_ok = False
        return None

    # ------------------------------------------------------------ writing
    def create_temp(self, rel: str) -> tuple[str, BinaryIO]:
        tmp = temp_name_for(rel)
        self._guard(tmp)
        path = self._p(tmp)
        try:
            # Exclusive create: never follows a symlink planted at the temp
            # name, and saves the round trip of removing a stale temp first.
            f = self.sftp.open(path, "wbx", bufsize=CHUNK)
        except IOError:
            try:
                self.sftp.remove(path)  # stale temp from an interrupted run
            except IOError:
                pass
            f = self.sftp.open(path, "wbx", bufsize=CHUNK)
        f.set_pipelined(True)
        return tmp, f

    def finish_temp(self, f) -> None:
        try:
            f.flush()
            if sftp_compat.has_extension(self.sftp, "fsync@openssh.com") is not False:
                try:
                    # Ask the server to fsync (OpenSSH extension). The server
                    # answers in order, so waiting for this reply also collects
                    # the acknowledgements of every pipelined write before it.
                    sftp_compat.fsync(self.sftp, f)
                except IOError as exc:
                    if not sftp_compat.is_unsupported(self.sftp, exc, "fsync@openssh.com"):
                        raise
            # every pipelined write acknowledged; raises the first write error
            sftp_compat.wait_for_writes(self.sftp, f)
        finally:
            f.close()

    def set_attrs(self, rel: str, mtime: float, mode: Optional[int]) -> None:
        self._guard(rel)
        sftp_compat.setstat(self.sftp, self._p(rel), mode, int(mtime))  # one round trip

    def set_dir_mtime(self, rel: str, mtime: float) -> None:
        self._guard(rel + "/x")
        path = self._p(rel)
        a = self.sftp.lstat(path)
        if not stat.S_ISDIR(a.st_mode or 0):
            raise UnsafePath(f"Not a folder: {rel}")
        self.sftp.utime(path, (int(mtime), int(mtime)))

    def replace(self, src_rel: str, dst_rel: str) -> None:
        """Atomically put src in place of dst (dst may or may not exist)."""
        self._guard(src_rel)
        self._guard(dst_rel)
        src, dst = self._p(src_rel), self._p(dst_rel)
        try:
            self.sftp.posix_rename(src, dst)
            return
        except IOError as exc:
            # Only work around a server that does not implement posix-rename.
            # Any other error (permission, disk, I/O) is reported unchanged.
            if not sftp_compat.is_unsupported(self.sftp, exc, "posix-rename@openssh.com"):
                raise
        self._replace_fallback(src, dst)

    def replace_new(self, src_rel: str, dst_rel: str) -> None:
        """Rename src to dst only if dst does not exist (plain SFTP rename,
        which never overwrites). Raises FileExistsError if it does. Used when
        the comparison found no destination, saving a stat round trip."""
        self._guard(src_rel)
        self._guard(dst_rel)
        try:
            self.sftp.rename(self._p(src_rel), self._p(dst_rel))
        except IOError as exc:
            try:
                self.sftp.lstat(self._p(dst_rel))
            except IOError:
                raise exc
            raise FileExistsError(dst_rel) from exc

    def entry_after_replace(self, rel: str, size: int, mtime: float,
                            mode: Optional[int]) -> Optional[Entry]:
        """The destination's state after a verified copy, without a stat
        round trip: SFTP v3 stores whole seconds, as set by set_attrs."""
        return Entry(rel, False, size, float(int(mtime)), (mode or 0) & 0o7777)

    def _replace_fallback(self, src: str, dst: str) -> None:
        """Replace without posix-rename, never deleting dst first.

        1. move the old dst aside to a hidden name, 2. rename src into place,
        3. remove the aside copy. If step 2 fails, the aside copy is renamed
        back, so the old file is never lost. (A crash between 1 and 2 leaves the
        old file under the hidden aside name, which syncs never touch.)"""
        try:
            self.sftp.lstat(dst)
            exists = True
        except FileNotFoundError:
            exists = False
        if not exists:
            self.sftp.rename(src, dst)
            return
        head, tail = posixpath.split(dst)
        aside = posixpath.join(head, f".{tail}.{_secrets.token_hex(4)}.old{TEMP_SUFFIX}")
        self.sftp.rename(dst, aside)
        try:
            self.sftp.rename(src, dst)
        except BaseException:
            try:
                self.sftp.rename(aside, dst)
            except IOError:
                pass  # the old file is still safe under the aside name
            raise
        try:
            self.sftp.remove(aside)
        except IOError:
            pass

    def _makedirs(self, path: str) -> None:
        parts = []
        while path and path != "/":
            try:
                st = self.sftp.stat(path)
                if stat.S_ISDIR(st.st_mode or 0):
                    break
                raise NotADirectoryError(path)
            except FileNotFoundError:
                parts.append(path)
                path = posixpath.dirname(path)
        for p in reversed(parts):
            try:
                self.sftp.mkdir(p)
            except IOError:
                st = self.sftp.stat(p)  # raced / already exists
                if not stat.S_ISDIR(st.st_mode or 0):
                    raise

    def move(self, src_rel: str, dst_rel: str) -> None:
        self._guard(src_rel)
        self._guard(dst_rel)
        dst = self._p(dst_rel)
        self._makedirs(posixpath.dirname(dst))
        self.replace(src_rel, dst_rel)

    def link(self, src_rel: str, dst_rel: str) -> None:
        """Hard-link on the server (hardlink@openssh.com). Raises
        LinkUnsupported if the server does not offer it."""
        self._guard(src_rel)
        self._guard(dst_rel)
        name = "hardlink@openssh.com"
        if sftp_compat.has_extension(self.sftp, name) is False:
            raise LinkUnsupported("The server does not support hard links")
        dst = self._p(dst_rel)
        self._makedirs(posixpath.dirname(dst))
        try:
            sftp_compat.extended(self.sftp, name, self._p(src_rel), dst)
        except IOError as exc:
            if sftp_compat.is_unsupported(self.sftp, exc, name):
                raise LinkUnsupported("The server does not support hard links") from exc
            raise

    def mkdir(self, rel: str) -> None:
        self._guard(rel + "/x")
        self._makedirs(self._p(rel))

    def remove(self, rel: str) -> None:
        self._guard(rel)
        self.sftp.remove(self._p(rel))

    def remove_temp(self, rel: str) -> None:
        try:
            self.sftp.remove(self._p(rel))
        except IOError:
            pass

    def rmdir(self, rel: str) -> bool:
        self._guard(rel)
        try:
            if self.sftp.listdir(self._p(rel)):
                return False
            self.sftp.rmdir(self._p(rel))
            return True
        except FileNotFoundError:
            return True
