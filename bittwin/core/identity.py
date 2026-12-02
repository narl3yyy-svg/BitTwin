"""Stable identity of a sync side, used as the key of its sync history.

A USB stick may mount as /media/u/USB today and /media/u/USB1 tomorrow; its
history must follow the drive, not the mount path. For local folders the key
is the filesystem UUID plus the folder's path inside that filesystem. Where
no UUID can be found (tmpfs, network mounts, unreadable /dev/disk/by-uuid)
the plain path is used, as before. SFTP sides are keyed by user, host, port
and remote path.
"""

from __future__ import annotations

import os
import posixpath
from typing import Optional

from .fscaps import Mount, mount_for, parse_mountinfo, read_mountinfo

BY_UUID = "/dev/disk/by-uuid"


def _uuid_for(dev: int, source: str, by_uuid: str) -> Optional[str]:
    """UUID of the block device with number dev (or, e.g. on btrfs where
    st_dev is a virtual number, of the mount's source device)."""
    try:
        names = os.listdir(by_uuid)
    except OSError:
        return None
    src_real = os.path.realpath(source) if source.startswith("/dev/") else ""
    by_source = None
    for name in sorted(names):
        link = os.path.join(by_uuid, name)
        try:
            if os.stat(link).st_rdev == dev:
                return name
        except OSError:
            continue
        if src_real and os.path.realpath(link) == src_real:
            by_source = name
    return by_source


def local_identity(root: str, mountinfo: Optional[str] = None,
                   by_uuid: str = BY_UUID) -> str:
    real = os.path.realpath(root)
    try:
        dev = os.stat(real).st_dev
    except OSError:
        return "file://" + real
    mounts = parse_mountinfo(read_mountinfo() if mountinfo is None else mountinfo)
    m: Optional[Mount] = mount_for(real, mounts)
    if m is None:
        return "file://" + real
    uuid = _uuid_for(dev, m.source, by_uuid)
    if not uuid:
        return "file://" + real
    inside = os.path.relpath(real, m.mnt)
    path = posixpath.normpath(posixpath.join(m.root or "/", "" if inside == "." else inside))
    return f"uuid://{uuid}{path}"
