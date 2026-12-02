"""Saved settings shared by the window and the command line.

Stored by Qt's QSettings in ~/.config/BitTwin/BitTwin.conf (QtCore only, so
the command line works without a display).
"""

from __future__ import annotations

import json

from .core.model import CompareMethod, Direction, Options, SyncMode


def qsettings():
    from PyQt6.QtCore import QSettings
    return QSettings("BitTwin", "BitTwin")


def load_options(s=None) -> Options:
    s = s if s is not None else qsettings()
    o = Options()
    try:
        o.mode = SyncMode(s.value("mode", o.mode.value))
        o.direction = Direction(s.value("direction", o.direction.value))
        o.compare = CompareMethod(s.value("compare", o.compare.value))
    except ValueError:
        pass
    o.time_tolerance = float(s.value("time_tolerance", o.time_tolerance))
    o.archive = s.value("archive", o.archive, type=bool)
    o.reverify_source = s.value("reverify_source", o.reverify_source, type=bool)
    # New key in 1.3: the default changed to off, and BitTwin 1.2 stored the
    # old default (on) for everyone, so the old key is deliberately ignored.
    o.conflict_newer_wins = s.value("conflicts_newer_wins", o.conflict_newer_wins, type=bool)
    o.retries = int(s.value("retries", o.retries))
    o.server_hash = s.value("server_hash", o.server_hash, type=bool)
    o.mass_delete_percent = float(s.value("mass_delete_percent", o.mass_delete_percent))
    o.mass_delete_count = int(s.value("mass_delete_count", o.mass_delete_count))
    ex = s.value("excludes", None)
    if ex:
        try:
            o.excludes = json.loads(ex)
        except ValueError:
            pass
    return o


def save_options(s, o: Options) -> None:
    s.setValue("mode", o.mode.value)
    s.setValue("direction", o.direction.value)
    s.setValue("compare", o.compare.value)
    s.setValue("time_tolerance", o.time_tolerance)
    s.setValue("archive", o.archive)
    s.setValue("reverify_source", o.reverify_source)
    s.setValue("conflicts_newer_wins", o.conflict_newer_wins)
    s.setValue("retries", o.retries)
    s.setValue("server_hash", o.server_hash)
    s.setValue("mass_delete_percent", o.mass_delete_percent)
    s.setValue("mass_delete_count", o.mass_delete_count)
    s.setValue("excludes", json.dumps(o.excludes))


def saved_connections(s=None) -> list[dict]:
    s = s if s is not None else qsettings()
    try:
        data = json.loads(s.value("sftp_saved", "[]"))
        return [d for d in data if isinstance(d, dict)]
    except (ValueError, TypeError):
        return []
