"""Collect Debian Installer remote syslog (UDP 514) into per-VM session files.

d-i sends installer messages with ``log_host=<collector> log_port=514``. Each
source address gets its own directory, a new file per session, a ``latest``
symlink for tailing and size-based rotation. Stdlib only so it runs from a stock
python image.
"""

from __future__ import annotations

import argparse
import datetime as dt
import pathlib
import socket
import sys
import time

MAX_BYTES_DEFAULT = 50 * 1024 * 1024
KEEP_DEFAULT = 5


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", default="/var/log/installer")
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=514)
    parser.add_argument("--max-bytes", type=int, default=MAX_BYTES_DEFAULT)
    parser.add_argument("--keep", type=int, default=KEEP_DEFAULT)
    return parser.parse_args()


class Session:
    """One log file for one source address."""

    def __init__(self, root: pathlib.Path, source: str, max_bytes: int, keep: int) -> None:
        self.source = source
        self.max_bytes = max_bytes
        self.keep = keep
        self.directory = root / source.replace(":", "_")
        self.directory.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.path = self.directory / f"{stamp}-{source.replace(':', '_')}.log"
        self.handle = self.path.open("a", encoding="utf-8", buffering=1)
        latest = self.directory / "latest.log"
        if latest.is_symlink() or latest.exists():
            latest.unlink()
        latest.symlink_to(self.path.name)
        self.size = 0

    def write(self, payload: str) -> None:
        stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        line = f"{stamp} {self.source} {payload.rstrip()}\n"
        self.handle.write(line)
        self.size += len(line.encode())
        if self.size >= self.max_bytes:
            self.rotate()

    def rotate(self) -> None:
        """Shift the current file aside and continue in a fresh one."""
        self.handle.close()
        name = self.path.name
        for index in range(self.keep - 1, 0, -1):
            older = self.directory / f"{name}.{index}"
            newer = self.directory / f"{name}.{index - 1}"
            if older.exists():
                older.unlink()
            if newer.exists():
                newer.rename(older)
        self.path.rename(self.directory / f"{name}.1")
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.path = self.directory / f"{stamp}-{self.source.replace(':', '_')}.log"
        self.handle = self.path.open("a", encoding="utf-8", buffering=1)
        latest = self.directory / "latest.log"
        if latest.is_symlink() or latest.exists():
            latest.unlink()
        latest.symlink_to(self.path.name)
        self.size = 0
        print(f"rotated to {self.path}", flush=True)


def main() -> int:
    args = parse_args()
    root = pathlib.Path(args.dir)
    root.mkdir(parents=True, exist_ok=True)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((args.bind, args.port))
    print(f"listening on {args.bind}:{args.port}/udp, logs under {root}", flush=True)

    sessions: dict[str, Session] = {}
    idle_expiry = 3600.0
    last_seen: dict[str, float] = {}
    while True:
        try:
            data, (source, _port) = sock.recvfrom(65535)
        except OSError as exc:
            print(f"recv error: {exc}", file=sys.stderr, flush=True)
            continue
        payload = data.decode("utf-8", "replace").strip()
        if not payload:
            continue
        session = sessions.get(source)
        if session is None:
            session = Session(root, source, args.max_bytes, args.keep)
            sessions[source] = session
            print(f"new session for {source}: {session.path}", flush=True)
        session.write(payload)
        last_seen[source] = time.time()
        print(f"{source} {payload}", flush=True)

        now = time.time()
        for address, seen in list(last_seen.items()):
            if now - seen > idle_expiry and address in sessions:
                sessions[address].handle.close()
                del sessions[address]
                del last_seen[address]
                print(f"closed idle session for {address}", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
