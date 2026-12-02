"""Benchmark: mirror many small files to the in-process test SFTP server.

  python3 tests/bench_sftp.py --files 2000 --size 4096 --latency-ms 5

--latency-ms adds a one-way delay in each direction through a small TCP
delay line (so 5 ms means a 10 ms round trip, like a fast internet link),
without serialising pipelined requests. Not part of the test suite.
"""

import argparse
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from collections import deque

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_STATE = tempfile.mkdtemp(prefix="bittwin-bench-state-")
os.environ["XDG_STATE_HOME"] = _STATE
os.environ["XDG_CONFIG_HOME"] = _STATE

from bittwin.core import session  # noqa: E402
from bittwin.core.fs_local import LocalFS  # noqa: E402
from bittwin.core.model import Options, SyncMode  # noqa: E402
from sftp_helpers import RemoteRig  # noqa: E402


class DelayProxy:
    """Forwards TCP traffic to target, holding every chunk for `delay` s."""

    def __init__(self, target_port, delay):
        self.delay = delay
        self.target = ("127.0.0.1", target_port)
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                a, _ = self.sock.accept()
            except OSError:
                return
            b = socket.create_connection(self.target)
            for s in (a, b):
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._pipe(a, b)
            self._pipe(b, a)

    def _pipe(self, src, dst):
        q = deque()
        cv = threading.Condition()

        def reader():
            while True:
                try:
                    data = src.recv(65536)
                except OSError:
                    data = b""
                with cv:
                    q.append((time.monotonic() + self.delay, data))
                    cv.notify()
                if not data:
                    return

        def writer():
            while True:
                with cv:
                    while not q:
                        cv.wait()
                    due, data = q.popleft()
                wait = due - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                if not data:
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    return
                try:
                    dst.sendall(data)
                except OSError:
                    return

        threading.Thread(target=reader, daemon=True).start()
        threading.Thread(target=writer, daemon=True).start()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", type=int, default=2000)
    ap.add_argument("--size", type=int, default=4096)
    ap.add_argument("--latency-ms", type=float, default=0.0)
    ap.add_argument("--reverify", action="store_true", help="re-read the source too")
    ap.add_argument("--server-hash", action="store_true")
    ap.add_argument("--parallel", type=int, default=None)
    args = ap.parse_args()

    rig = RemoteRig(exec_mode="direct" if args.server_hash else None)
    try:
        for i in range(args.files):
            d = os.path.join(rig.L, f"d{i // 100:03d}")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, f"f{i:05d}.bin"), "wb") as f:
                f.write(os.urandom(args.size))
        if args.latency_ms:
            proxy = DelayProxy(rig.server.port, args.latency_ms / 1000.0)
            rig.server.port = proxy.port
        rfs, lfs = rig.open(), LocalFS(rig.L)
        opts = Options(mode=SyncMode.MIRROR, reverify_source=args.reverify)
        if args.server_hash and hasattr(opts, "server_hash"):
            opts.server_hash = True
        if args.parallel is not None and hasattr(opts, "parallel"):
            opts.parallel = args.parallel
        t0 = time.monotonic()
        items = session.compare(lfs, rfs, opts)
        t1 = time.monotonic()
        s = session.synchronize(lfs, rfs, opts, items)
        t2 = time.monotonic()
        assert s.failed == 0, s.errors[:3]
        assert s.copied == args.files, s.copied
        print(f"files={args.files} size={args.size} latency={args.latency_ms}ms "
              f"parallel={getattr(opts, 'parallel', 1)} "
              f"compare={t1 - t0:.2f}s sync={t2 - t1:.2f}s "
              f"({args.files / (t2 - t1):.0f} files/s)")
    finally:
        rig.close()
        shutil.rmtree(_STATE, ignore_errors=True)


if __name__ == "__main__":
    main()
