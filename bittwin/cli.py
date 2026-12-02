"""BitTwin on the command line (no display needed).

  bittwin compare LEFT RIGHT [--mode mirror|update|two-way] [--direction ltr|rtl]
                             [--content] [--json]
  bittwin sync    LEFT RIGHT [same options] [--yes] [--allow-mass-delete]
  bittwin verify  LEFT RIGHT [--json]
  bittwin scrub   LEFT RIGHT [--repair] [--json]
  bittwin pair    list | run NAME [--yes] [--allow-mass-delete] [--json]

A side is a local folder or sftp://user@host[:port]/path. SFTP sides use the
connection saved in the window (key file, auth) and, if you chose to save it,
the passphrase from the system keyring. Unknown server keys are refused here:
trust a server in the window first.

Exit codes: 0 in sync / success, 1 differences found (compare, verify),
2 errors, 3 corruption found (scrub), 130 cancelled (Ctrl+C stops safely
within the current file, like Cancel in the window).

Uses the same engine, settings (archive, retries, excludes, ...) and safety
checks as the window. Nothing runs in the background and nothing is
scheduled.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import signal
import sys
import threading
from typing import Optional
from urllib.parse import unquote, urlsplit

from . import __version__
from .core import guard, pairs, session
from .core.location import Location
from .core.model import (Action, Cancelled, CompareMethod, Direction, Options, PlanItem,
                         Status, SyncMode)

COMMANDS = ("compare", "sync", "verify", "scrub", "pair")
EXIT_OK, EXIT_DIFF, EXIT_ERROR, EXIT_CORRUPT, EXIT_CANCEL = 0, 1, 2, 3, 130

MODES = {"mirror": SyncMode.MIRROR, "update": SyncMode.UPDATE, "two-way": SyncMode.TWO_WAY}
ARROW = {Action.COPY_LTR: "copy  →", Action.COPY_RTL: "copy  ←", Action.MKDIR_RIGHT: "mkdir →",
         Action.MKDIR_LEFT: "mkdir ←", Action.DELETE_RIGHT: "remove right",
         Action.DELETE_LEFT: "remove left", Action.MOVE_RIGHT: "move  →",
         Action.MOVE_LEFT: "move  ←", Action.SKIP: "skip"}


class CliError(Exception):
    pass


def wants_cli(argv: list[str]) -> bool:
    if argv and argv[0] in COMMANDS:
        return True
    if argv and argv[0] in ("-h", "--help") and not _have_display():
        return True
    return not _have_display()


def _have_display() -> bool:
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
                or os.environ.get("QT_QPA_PLATFORM"))


# ------------------------------------------------------------------ sides
def parse_side(text: str, saved: Optional[list[dict]] = None) -> Location:
    """A local folder or sftp://user@host[:port]/path (a saved connection)."""
    if not text.startswith("sftp://"):
        path = os.path.abspath(os.path.expanduser(text))
        if not os.path.isdir(path):
            raise CliError(f"Folder does not exist: {path}")
        return Location("local", path)
    u = urlsplit(text)
    if not u.hostname or not u.username:
        raise CliError(f"Use sftp://user@host[:port]/path, not {text}")
    port = u.port or 22
    path = unquote(u.path) or "/"
    if saved is None:
        from .settings import saved_connections
        saved = saved_connections()
    for d in saved:
        if (d.get("host") == u.hostname and d.get("username") == unquote(u.username)
                and int(d.get("port", 22)) == port):
            loc = Location.from_dict({"kind": "sftp", "sftp": dict(d, remote_path=path)})
            return loc
    raise CliError(f"No saved SFTP connection for {unquote(u.username)}@{u.hostname}:{port}. "
                   "Add and test it once in the BitTwin window (it is then saved).")


def _open(loc: Location, interactive: bool):
    from .core.fs_sftp import HostKeyChanged, UnknownHostKey
    try:
        return loc.open()
    except UnknownHostKey as exc:
        raise CliError(f"Unknown host key for {exc.hostname} ({exc.key_type} "
                       f"{exc.fingerprint}). The command line never trusts a new server: "
                       "connect once in the BitTwin window and confirm the fingerprint.")
    except HostKeyChanged as exc:
        raise CliError(str(exc))
    except PermissionError as exc:
        cfg = loc.sftp
        if loc.kind == "sftp" and interactive:
            what = "Key passphrase" if cfg.auth == "key" else "Password"
            secret = getpass.getpass(f"{what} for {cfg.username}@{cfg.host}: ")
            if cfg.auth == "key":
                cfg.passphrase = secret
            else:
                cfg.password = secret
            try:
                return loc.open()
            except PermissionError as exc2:
                raise CliError(str(exc2))
        raise CliError(str(exc))
    except (OSError, ConnectionError) as exc:
        raise CliError(str(exc))


# ---------------------------------------------------------------- output
def _item_json(it: PlanItem) -> dict:
    d = {"path": it.rel, "status": it.status.value, "action": it.action.value}
    if it.note:
        d["note"] = it.note
    if it.move_from:
        d["from"] = it.move_from
    if it.error:
        d["error"] = it.error
    if it.digest:
        d["sha256"] = it.digest
    return d


def _differs(items: list[PlanItem]) -> bool:
    return any(it.status not in (Status.EQUAL, Status.SYMLINK) for it in items)


def _print_plan(items: list[PlanItem], out) -> None:
    for it in items:
        if it.action == Action.NONE and it.status == Status.EQUAL:
            continue
        if it.action == Action.NONE and it.moved_to:
            continue
        what = ARROW.get(it.action, "keep")
        extra = f"   ({it.note})" if it.note else ""
        if it.move_from:
            extra = f"   (from {it.move_from})"
        # repr-escape control characters so a file name can't rewrite the terminal
        name = it.rel if it.rel.isprintable() else repr(it.rel)
        print(f"  {what:<13} {name}{extra}", file=out)


def _stats_line(st: dict) -> str:
    return (f"{st['ltr'] + st['mk_r']} to the right, {st['rtl'] + st['mk_l']} to the left, "
            f"{st['mv_l'] + st['mv_r']} moves, {st['del_l'] + st['del_r']} removals, "
            f"{st['skip']} skipped")


# ---------------------------------------------------------------- cancel
class _CtrlC:
    """First Ctrl+C: stop safely within the current file. Second: abort."""

    def __init__(self):
        self.event = threading.Event()
        self._old = None

    def __enter__(self):
        if threading.current_thread() is threading.main_thread():
            self._old = signal.signal(signal.SIGINT, self._handle)
        return self

    def _handle(self, signum, frame):
        if self.event.is_set():
            raise KeyboardInterrupt
        self.event.set()
        print("\nStopping safely after the current step… (Ctrl+C again to abort)",
              file=sys.stderr)

    def __exit__(self, *exc):
        if self._old is not None:
            signal.signal(signal.SIGINT, self._old)
        return False

    def __call__(self) -> bool:
        return self.event.is_set()


# ---------------------------------------------------------------- commands
def _opts(args, base: Options) -> Options:
    o = Options(**{**base.__dict__, "excludes": list(base.excludes)})
    if getattr(args, "mode", None):
        o.mode = MODES[args.mode]
    if getattr(args, "direction", None):
        o.direction = Direction.LEFT_TO_RIGHT if args.direction == "ltr" else Direction.RIGHT_TO_LEFT
    if getattr(args, "content", False):
        o.compare = CompareMethod.CONTENT
    return o


def _pair_check(lfs, rfs) -> None:
    if lfs.kind == rfs.kind == "local":
        a, b = os.path.realpath(lfs.root), os.path.realpath(rfs.root)
        if a == b:
            raise CliError("Left and right are the same folder.")
        if a.startswith(b.rstrip("/") + "/") or b.startswith(a.rstrip("/") + "/"):
            raise CliError("One folder is inside the other.")


class Runner:
    def __init__(self, out=None, err=None, stdin=None, cancel=None, options=None):
        self.out = out or sys.stdout
        self.err = err or sys.stderr
        self.stdin = stdin or sys.stdin
        self.cancel = cancel
        self.options = options

    def base_options(self) -> Options:
        if self.options is not None:
            return self.options
        from .settings import load_options
        return load_options()

    def say(self, *a):
        print(*a, file=self.err)

    def interactive(self) -> bool:
        try:
            return self.stdin.isatty()
        except (AttributeError, ValueError):
            return False

    def open_both(self, left: Location, right: Location):
        lfs = _open(left, self.interactive())
        try:
            rfs = _open(right, self.interactive())
        except BaseException:
            lfs.close()
            raise
        return lfs, rfs

    # --- compare / verify
    def compare(self, left, right, opts: Options, as_json: bool) -> int:
        lfs, rfs = self.open_both(left, right)
        try:
            _pair_check(lfs, rfs)
            items = session.compare(lfs, rfs, opts, self.cancel)
            st = guard.plan_stats(items)
            differs = _differs(items)
            if as_json:
                json.dump({"left": lfs.display, "right": rfs.display, "mode": opts.mode.value,
                           "compare": opts.compare.value, "in_sync": not differs,
                           "stats": st,
                           "items": [_item_json(i) for i in items if i.status != Status.EQUAL]},
                          self.out, indent=1)
                print(file=self.out)
            else:
                _print_plan(items, self.out)
                how = "bit for bit" if opts.compare == CompareMethod.CONTENT else "by size + date"
                print(("In sync" if not differs else "Differences found") +
                      f" ({len(items)} items compared {how}): {_stats_line(st)}", file=self.out)
            return EXIT_DIFF if differs else EXIT_OK
        finally:
            lfs.close()
            rfs.close()

    # --- sync
    def sync(self, left, right, opts: Options, yes: bool, allow_mass: bool,
             as_json: bool) -> int:
        lfs, rfs = self.open_both(left, right)
        try:
            _pair_check(lfs, rfs)
            items = session.compare(lfs, rfs, opts, self.cancel)
            st = guard.plan_stats(items)
            g = guard.deletion_guard(items, opts, lfs, rfs)
            work = [i for i in items if i.action not in (Action.NONE, Action.SKIP)]
            if not as_json:
                _print_plan(items, self.out)
                print(f"Plan: {_stats_line(st)}", file=self.out)
            for msg in g.messages:
                self.say(f"WARNING: {msg}")
            if not work:
                if as_json:
                    json.dump({"synced": True, "copied": 0, "stats": st}, self.out)
                    print(file=self.out)
                else:
                    print("Nothing to do.", file=self.out)
                return EXIT_OK
            if g.needs_second_confirmation and not allow_mass:
                self.say("Refusing: this sync would remove a large part of a side (see above). "
                         "Check the folders, then run again with --allow-mass-delete.")
                return EXIT_ERROR
            if not yes:
                if not self.interactive():
                    self.say("Not a terminal: add --yes to run the sync.")
                    return EXIT_ERROR
                self.err.write("Start the sync? [y/N] ")
                self.err.flush()
                if self.stdin.readline().strip().lower() not in ("y", "yes"):
                    self.say("Nothing was changed.")
                    return EXIT_OK
            progress = None
            if self.interactive() and not as_json:
                last = {"pct": -1}

                def show(p):
                    pct = int(100 * p["done"] / max(p["total"], 1))
                    if pct != last["pct"]:
                        last["pct"] = pct
                        self.err.write(f"\r{pct:3d}%  {p.get('phase', '')}"[:79].ljust(79))
                        self.err.flush()
                progress = show
            s = session.synchronize(lfs, rfs, opts, items, self.cancel, progress)
            if progress:
                self.err.write("\n")
            if as_json:
                json.dump({"synced": not (s.failed or s.cancelled), "copied": s.copied,
                           "verified": s.verified, "moved": s.moved, "removed": s.deleted,
                           "folders": s.dirs_created, "failed": s.failed,
                           "cancelled": s.cancelled, "log": s.log_path,
                           "errors": [{"path": p, "error": e} for p, e in s.errors]},
                          self.out, indent=1)
                print(file=self.out)
            else:
                print(f"Copied {s.copied} (all verified with SHA-256), moved {s.moved}, "
                      f"removed {s.deleted}, folders {s.dirs_created}, failed {s.failed}."
                      f"  Log: {s.log_path}", file=self.out)
                for p, e in s.errors:
                    print(f"  FAILED {p}: {e}", file=self.out)
            if s.cancelled:
                return EXIT_CANCEL
            return EXIT_ERROR if s.failed else EXIT_OK
        finally:
            lfs.close()
            rfs.close()

    # --- scrub
    def scrub(self, left, right, opts: Options, repair: bool, as_json: bool) -> int:
        lfs, rfs = self.open_both(left, right)
        try:
            _pair_check(lfs, rfs)
            r = session.scrub(lfs, rfs, opts, self.cancel)
            if r.cancelled:
                return EXIT_CANCEL
            bad = r.corrupted
            repaired, failed = [], []
            if repair and bad:
                items, s = session.repair(lfs, rfs, opts, r, self.cancel)
                repaired = [i.rel for i in items if i.done and not i.error]
                failed = [(i.rel, i.error) for i in items if i.error]
                if s.cancelled:
                    return EXIT_CANCEL
            if as_json:
                json.dump({"ok": r.ok, "unknown": r.unknown, "checked_bytes": r.checked_bytes,
                           "corrupted": [{"path": i.rel, "left": i.left, "right": i.right,
                                          "repairable": i.repairable or None} for i in bad],
                           "unreadable": [{"path": i.rel, "error": i.error} for i in r.errors],
                           "repaired": repaired,
                           "repair_failed": [{"path": p, "error": e} for p, e in failed]},
                          self.out, indent=1)
                print(file=self.out)
            else:
                for i in bad:
                    where = " and ".join(s for s, v in (("left", i.left), ("right", i.right))
                                         if v == "corrupt")
                    fix = {"ltr": "repairable from left", "rtl": "repairable from right"}.get(
                        i.repairable, "no good copy left")
                    name = i.rel if i.rel.isprintable() else repr(i.rel)
                    print(f"  CORRUPT ({where}; {fix})  {name}", file=self.out)
                for i in r.errors:
                    print(f"  UNREADABLE  {i.rel}: {i.error}", file=self.out)
                print(f"Scrub: {r.ok} OK, {len(bad)} corrupted, {r.unknown} without a stored "
                      f"hash, {len(r.errors)} unreadable.", file=self.out)
                if repair and bad:
                    print(f"Repaired {len(repaired)}, failed {len(failed)}.", file=self.out)
            if failed or r.errors:
                return EXIT_ERROR if not bad else EXIT_CORRUPT
            return EXIT_CORRUPT if bad else EXIT_OK
        finally:
            lfs.close()
            rfs.close()


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="bittwin", description="Verified, bit-for-bit folder sync. Without a command "
        "(and with a display) the window opens.",
        epilog="Exit codes: 0 in sync/success, 1 differences, 2 errors, 3 corruption found, "
               "130 cancelled.")
    ap.add_argument("--version", action="version", version=f"BitTwin {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def sides(p):
        p.add_argument("left", help="folder or sftp://user@host[:port]/path")
        p.add_argument("right", help="folder or sftp://user@host[:port]/path")

    def how(p):
        p.add_argument("--mode", choices=list(MODES))
        p.add_argument("--direction", choices=["ltr", "rtl"])
        p.add_argument("--content", action="store_true", help="compare bit for bit (SHA-256)")
        p.add_argument("--json", action="store_true", help="machine-readable output")

    p = sub.add_parser("compare", help="show what a sync would do")
    sides(p)
    how(p)
    p = sub.add_parser("sync", help="compare, show the plan, then sync after confirmation")
    sides(p)
    how(p)
    p.add_argument("--yes", "-y", action="store_true", help="don't ask")
    p.add_argument("--allow-mass-delete", action="store_true",
                   help="allow a sync that removes a large part of a side")
    p = sub.add_parser("verify", help="hash both sides and prove they're identical")
    sides(p)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("scrub", help="look for silent corruption using stored hashes")
    sides(p)
    p.add_argument("--repair", action="store_true",
                   help="restore corrupted files from the good side (verified copy)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("pair", help="saved folder pairs")
    psub = p.add_subparsers(dest="pair_cmd", required=True)
    pl = psub.add_parser("list")
    pl.add_argument("--json", action="store_true")
    pr = psub.add_parser("run", help="sync a saved pair")
    pr.add_argument("name")
    pr.add_argument("--yes", "-y", action="store_true")
    pr.add_argument("--allow-mass-delete", action="store_true")
    pr.add_argument("--json", action="store_true")
    return ap


def main(argv: Optional[list[str]] = None, runner: Optional[Runner] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    ap = build_parser()
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return EXIT_ERROR if exc.code else EXIT_OK
    with _CtrlC() as ctrl_c:
        r = runner or Runner()
        if r.cancel is None:
            r.cancel = ctrl_c
        try:
            return _dispatch(args, r)
        except CliError as exc:
            r.say(f"bittwin: {exc}")
            return EXIT_ERROR
        except (Cancelled, KeyboardInterrupt):
            r.say("Cancelled.")
            return EXIT_CANCEL
        except Exception as exc:  # noqa: BLE001 - report, don't dump a traceback
            if os.environ.get("BITTWIN_DEBUG"):
                raise
            r.say(f"bittwin: {exc.__class__.__name__}: {exc}")
            return EXIT_ERROR


def _dispatch(args, r: Runner) -> int:
    base = r.base_options()
    if args.cmd == "pair":
        if args.pair_cmd == "list":
            ps = pairs.load_all()
            if args.json:
                json.dump([{"name": p.name, **p.to_dict()} for p in ps], r.out, indent=1)
                print(file=r.out)
            else:
                for p in ps:
                    arrow = "⇄" if p.mode == SyncMode.TWO_WAY else (
                        "→" if p.direction == Direction.LEFT_TO_RIGHT else "←")
                    print(f"{p.name}\t{p.left.label} {arrow} {p.right.label}\t"
                          f"{p.mode.value}", file=r.out)
                if not ps:
                    print("No saved pairs (save one in the window: Pairs → Save current…).",
                          file=r.out)
            return EXIT_OK
        p = pairs.get(args.name)
        if p is None:
            raise CliError(f"No saved pair named {args.name!r} (see: bittwin pair list)")
        return r.sync(p.left, p.right, p.apply_to(base), args.yes, args.allow_mass_delete,
                      args.json)
    left, right = parse_side(args.left), parse_side(args.right)
    if args.cmd == "compare":
        return r.compare(left, right, _opts(args, base), args.json)
    if args.cmd == "verify":
        o = _opts(args, base)
        o.compare = CompareMethod.CONTENT
        return r.compare(left, right, o, args.json)
    if args.cmd == "sync":
        return r.sync(left, right, _opts(args, base), args.yes, args.allow_mass_delete,
                      args.json)
    if args.cmd == "scrub":
        return r.scrub(left, right, _opts(args, base), args.repair, args.json)
    raise CliError(f"Unknown command {args.cmd}")
