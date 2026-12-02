"""What can a target filesystem store? Case sensitivity and name rules.

Linux's vfat/exfat/ntfs drivers (and most SMB shares) treat names that differ
only in case as the same file, refuse names with : ? " \\ * < > | or control
characters, and silently drop a trailing dot (so 'notes.' becomes 'notes').
BitTwin must know this before copying, or two source files end up as one.
"""

from __future__ import annotations

import fcntl
import os
import re
import struct
import sys
from typing import NamedTuple, Optional

from .model import FSCaps

# Filesystem types whose names are case-insensitive and Windows-restricted.
# NTFS can technically hold case-only twins, but Windows cannot use them, so
# it is treated like FAT (the safe choice: such names are flagged, not merged).
WINDOWS_LIKE = {"vfat", "msdos", "exfat", "ntfs", "ntfs3", "fuseblk", "cifs", "smb3", "smbfs"}

_BAD_CHARS = set(':?"\\*<>|') | {chr(c) for c in range(32)}
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}

_FS_CASEFOLD_FL = 0x40000000


def _ioc_getflags() -> int:
    # _IOR('f', 1, long)
    return (2 << 30) | (struct.calcsize("l") << 16) | (ord("f") << 8) | 1


def _unescape(field: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


class Mount(NamedTuple):
    mnt: str        # mount point
    fstype: str
    opts: str       # super options
    root: str = "/"     # folder of the filesystem mounted there (bind mounts)
    dev: str = ""       # "major:minor"
    source: str = ""    # e.g. /dev/sdb1


def read_mountinfo() -> str:
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def parse_mountinfo(text: str) -> list[Mount]:
    """Entries of /proc/self/mountinfo."""
    out = []
    for line in text.splitlines():
        parts = line.split(" ")
        try:
            sep = parts.index("-")
            out.append(Mount(_unescape(parts[4]), parts[sep + 1],
                             parts[sep + 3] if len(parts) > sep + 3 else "",
                             _unescape(parts[3]), parts[2],
                             _unescape(parts[sep + 2]) if len(parts) > sep + 2 else ""))
        except (ValueError, IndexError):
            continue
    return out


def mount_for(path: str, mounts: list[Mount]) -> Optional[Mount]:
    """The mount entry a path lives on (longest matching mount point; the
    last one wins for stacked mounts)."""
    best = None
    for m in mounts:
        mnt = m.mnt
        if path == mnt or path.startswith(mnt.rstrip("/") + "/"):
            if best is None or len(mnt) >= len(best.mnt):
                best = m
    return best


def _has_casefold_flag(path: str) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return False
    try:
        buf = bytearray(8)
        fcntl.ioctl(fd, _ioc_getflags(), buf, True)
        flags = int.from_bytes(bytes(buf[:4]), sys.byteorder)
        return bool(flags & _FS_CASEFOLD_FL)
    except OSError:
        return False
    finally:
        os.close(fd)


def local_caps(root: str, mountinfo: Optional[str] = None) -> FSCaps:
    real = os.path.realpath(root)
    if mountinfo is None:
        mountinfo = read_mountinfo()
    m = mount_for(real, parse_mountinfo(mountinfo))
    fstype = m.fstype if m else ""
    if fstype in WINDOWS_LIKE:
        return FSCaps(True, True, fstype)
    if _has_casefold_flag(real):  # ext4/f2fs folder with chattr +F
        return FSCaps(True, False, fstype + " (casefold)")
    return FSCaps(False, False, fstype)


def name_problem(rel: str) -> str:
    """Why rel cannot be stored on a FAT/exFAT/NTFS-style filesystem ('' if it can)."""
    for part in rel.split("/"):
        bad = sorted({c for c in part if c in _BAD_CHARS})
        if bad:
            shown = " ".join(repr(c)[1:-1] if ord(c) >= 32 else f"\\x{ord(c):02x}" for c in bad)
            return f"'{part}' contains characters this drive can't store: {shown}"
        if part.endswith(".") or part.endswith(" "):
            return f"'{part}' ends with a dot or space, which this drive would drop"
    return ""


def reserved_name(rel: str) -> str:
    """Windows device names (CON, NUL, COM1...). Linux drivers accept them,
    but Windows cannot open such files."""
    for part in rel.split("/"):
        if part.split(".")[0].upper() in _RESERVED:
            return part
    return ""
