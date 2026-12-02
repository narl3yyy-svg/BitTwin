"""A sync side: either a local folder or an SFTP folder."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .fs_local import LocalFS


@dataclass
class Location:
    kind: str = "local"            # "local" or "sftp"
    path: str = ""                 # local folder
    sftp: Optional[object] = None  # SFTPConfig

    @property
    def is_set(self) -> bool:
        return bool(self.path) if self.kind == "local" else self.sftp is not None

    @property
    def label(self) -> str:
        if self.kind == "sftp" and self.sftp is not None:
            return self.sftp.label
        return self.path

    def to_dict(self) -> dict:
        """Everything needed to find this side again - never secrets."""
        if not self.is_set:
            return {}
        if self.kind == "sftp":
            return {"kind": "sftp", "sftp": self.sftp.public_dict()}
        return {"kind": "local", "path": self.path}

    @classmethod
    def from_dict(cls, d: dict) -> "Location":
        if d.get("kind") == "sftp" and isinstance(d.get("sftp"), dict):
            from .fs_sftp import SFTPConfig
            fields = {k: v for k, v in d["sftp"].items()
                      if k in ("host", "port", "username", "auth", "key_path",
                               "remote_path", "remember_secret")}
            return cls("sftp", sftp=SFTPConfig(**fields))
        if d.get("kind") == "local" and d.get("path"):
            return cls("local", str(d["path"]))
        return cls()

    def open(self):
        if self.kind == "sftp":
            from . import secrets
            from .fs_sftp import SFTPFS
            secrets.fill_in(self.sftp)  # saved passphrase, if the user chose to keep one
            return SFTPFS(self.sftp)
        return LocalFS(self.path)
