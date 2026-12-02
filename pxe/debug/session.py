"""Follow one Debian installer session: PVE metadata, serial console, remote syslog.

The tool ties the three channels together so a failed installation can be read
after the fact without anyone copying text off a console:

    session.py watch --vmid 114          # collect until Ctrl-C
    session.py report <session-dir>      # summarise what went wrong
    session.py attach --vmid 114         # serial console only, to the terminal

Each watch run creates /srv/pxe/logs/sessions/<utc>-vm<id>/ with:

    meta.json    vm id, name, node, firmware, mac, ip, profile, start/end
    serial.log   everything the installer wrote to ttyS0
    syslog.log   everything the installer sent to the PXE log collector

One attach per VM at a time: a lock file prevents a second console process from
stealing the socket, and the websocket is closed on exit.

Serial note: PVE's termproxy endpoint is accepted with a token, but the stream it
serves is VNC-framed, so this client can connect yet receives no terminal bytes
until the framing is implemented. The syslog channel is independent of it and is
the authoritative installer log; treat a silent serial.log as "console not
captured", never as "installer silent".
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import json
import os
import pathlib
import re
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.parse
import urllib.request

DEFAULT_PVE = "192.168.2.243"
DEFAULT_TOKEN = "~/.config/ugrpc/pve-token"
DEFAULT_SESSIONS = "/srv/pxe/logs/sessions"
SYSLOG_ROOT = pathlib.Path("/srv/pxe/logs/installer")
LOCK_DIR = pathlib.Path("/tmp")
ERROR_PATTERNS = re.compile(
    r"(error|failed|failure|critical|panic|warning \*\*|permission denied|no space|"
    r"cannot|unable to|debootstrap-failed|bootstrap-base)",
    re.IGNORECASE,
)


class Pve:
    """Thin PVE API client using a token file."""

    def __init__(self, host: str, token_file: str) -> None:
        self.host = host
        self.token = pathlib.Path(token_file).expanduser().read_text(encoding="utf-8").strip()

    def call(self, path: str, method: str = "GET") -> dict:
        request = urllib.request.Request(f"https://{self.host}:8006/api2/json{path}", method=method)
        request.add_header("Authorization", f"PVEAPIToken=hermes@pve!installer={self.token}")
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(request, context=context, timeout=20) as response:
            return json.loads(response.read())

    def locate(self, vmid: int) -> tuple[str, str]:
        """Return (node, name) for a VM anywhere in the cluster."""
        for resource in self.call("/cluster/resources?type=vm")["data"]:
            if int(resource["vmid"]) == vmid:
                return resource["node"], resource.get("name", f"vm{vmid}")
        raise SystemExit(f"vm {vmid} not found in the cluster")

    def config(self, node: str, vmid: int) -> dict:
        return self.call(f"/nodes/{node}/qemu/{vmid}/config")["data"]

    def status(self, node: str, vmid: int) -> dict:
        return self.call(f"/nodes/{node}/qemu/{vmid}/status/current")["data"]

    def termproxy(self, node: str, vmid: int) -> dict:
        return self.call(f"/nodes/{node}/qemu/{vmid}/termproxy", "POST")["data"]


def firmware_of(config: dict) -> str:
    """Return the firmware mode recorded in a VM configuration."""
    return "uefi" if str(config.get("bios", "seabios")) == "ovmf" else "bios"


def mac_of(config: dict) -> str:
    """Return the first network MAC address of a VM."""
    match = re.search(r"([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})", str(config.get("net0", "")))
    return match.group(1).lower() if match else ""


def neighbour_ip(mac: str) -> str:
    """Return the current IPv4 address for a MAC from the neighbour table."""
    if not mac:
        return ""
    try:
        output = os.popen("ip neigh").read()
    except OSError:
        return ""
    for line in output.splitlines():
        if mac in line.lower():
            return line.split()[0]
    return ""


class Serial:
    """A single websocket session to a VM's serial console."""

    def __init__(self, pve: Pve, node: str, vmid: int, sink) -> None:  # noqa: ANN001
        self.pve = pve
        self.node = node
        self.vmid = vmid
        self.sink = sink
        self.socket: ssl.SSLSocket | None = None
        self.lock = open(LOCK_DIR / f"pve-serial-{vmid}.lock", "w")  # noqa: SIM115
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(f"another console process is already attached to vm {vmid}") from None

    def connect(self) -> None:
        proxy = self.pve.termproxy(self.node, self.vmid)
        ticket = urllib.parse.quote(proxy["ticket"], safe="")
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        raw = socket.create_connection((self.pve.host, 8006), timeout=20)
        sock = context.wrap_socket(raw, server_hostname=self.pve.host)
        key = base64.b64encode(os.urandom(16)).decode()
        path = (
            f"/api2/json/nodes/{self.node}/qemu/{self.vmid}/vncwebsocket"
            f"?port={proxy['port']}&vncticket={ticket}"
        )
        sock.sendall(
            (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {self.pve.host}:8006\r\n"
                f"Authorization: PVEAPIToken=hermes@pve!installer={self.pve.token}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                "Sec-WebSocket-Protocol: binary\r\n\r\n"
            ).encode()
        )
        banner = b""
        while b"\r\n\r\n" not in banner:
            chunk = sock.recv(4096)
            if not chunk:
                raise SystemExit("console handshake closed early")
            banner += chunk
        head = banner.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        if "101" not in head.split("\r\n")[0]:
            raise SystemExit(f"console handshake failed: {head.splitlines()[0]}")
        self.socket = sock

    def pump(self, stop: threading.Event) -> None:
        """Read frames until stopped, reconnecting across guest reboots."""
        while not stop.is_set():
            if self.socket is None:
                try:
                    self.connect()
                except (SystemExit, OSError) as exc:
                    print(f"serial reconnect failed: {exc}", file=sys.stderr)
                    time.sleep(2.0)
                    continue
            self._pump_once(stop)
            if not stop.is_set():
                print("serial stream ended, reconnecting", file=sys.stderr)
                self._drop()
                time.sleep(2.0)

    def _drop(self) -> None:
        if self.socket is not None:
            try:
                self.socket.close()
            except OSError:
                pass
            self.socket = None

    def _pump_once(self, stop: threading.Event) -> None:
        assert self.socket is not None
        self.socket.settimeout(1.0)
        while not stop.is_set():
            try:
                header = self.socket.recv(2)
            except TimeoutError:
                continue
            except OSError:
                break
            if len(header) < 2:
                break
            opcode = header[0] & 0x0F
            length = header[1] & 0x7F
            if length == 126:
                length = struct.unpack(">H", self.socket.recv(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self.socket.recv(8))[0]
            payload = b""
            while len(payload) < length:
                chunk = self.socket.recv(length - len(payload))
                if not chunk:
                    break
                payload += chunk
            if opcode == 8:
                break
            if payload and payload[0] == 0:
                self.sink(payload[1:])

    def close(self) -> None:
        if self.socket is not None:
            try:
                self.socket.close()
            except OSError:
                pass
            self.socket = None
        try:
            fcntl.flock(self.lock, fcntl.LOCK_UN)
            self.lock.close()
        except OSError:
            pass


def _terminal_writer(handle, echo: bool = True):  # noqa: ANN001, ANN202
    """Return a sink that appends bytes to a file and optionally echoes them."""

    def write(data: bytes) -> None:
        text = data.decode("utf-8", "replace")
        handle.write(text)
        handle.flush()
        if echo:
            sys.stdout.write(text)
            sys.stdout.flush()

    return write


def _line_writer(handle):  # noqa: ANN001, ANN202
    """Return a sink that appends complete text lines to a file."""

    def write(line: str) -> None:
        handle.write(line)
        handle.flush()

    return write


def follow(path: pathlib.Path, sink, stop: threading.Event) -> None:  # noqa: ANN001
    """Follow a size-rotated, symlinked session file.

    The collector repoints ``latest.log`` at a new file for every installer boot;
    a reader that keeps the first handle open would silently stop at the second
    boot, so the target is re-checked on every poll.
    """
    handle = None
    current = ""
    while not stop.is_set():
        target = ""
        try:
            if path.is_symlink():
                target = os.readlink(path)
        except OSError:
            target = ""
        if handle is None or target != current:
            if handle is not None:
                handle.close()
                handle = None
            if path.exists():
                handle = path.open("r", encoding="utf-8", errors="replace")
                handle.seek(0, os.SEEK_END if not current else os.SEEK_SET)
                current = target
        if handle is None:
            time.sleep(0.5)
            continue
        line = handle.readline()
        if line:
            sink(line)
        else:
            time.sleep(0.3)
    if handle is not None:
        handle.close()


def profile_from_nginx(ip: str) -> str:
    """Best-effort profile name from the HTTP log line that fetched the preseed."""
    try:
        text = os.popen("sudo -n docker logs --tail 400 pxe-nginx 2>/dev/null").read()
    except OSError:
        return ""
    matches = [line for line in text.splitlines() if ip in line and "/preseed/" in line]
    if not matches:
        return ""
    match = re.search(r"/preseed/([a-z0-9-]+)\.cfg", matches[-1])
    return match.group(1) if match else ""


def cmd_watch(args: argparse.Namespace) -> int:
    pve = Pve(args.pve, args.token)
    node, name = pve.locate(args.vmid)
    config = pve.config(node, args.vmid)
    firmware = firmware_of(config)
    mac = mac_of(config)
    ip = args.ip or neighbour_ip(mac)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    session = pathlib.Path(args.sessions) / f"{stamp}-vm{args.vmid}"
    session.mkdir(parents=True, exist_ok=True)
    meta = {
        "vmid": args.vmid,
        "node": node,
        "name": name,
        "firmware": firmware,
        "mac": mac,
        "ip": ip,
        "profile": profile_from_nginx(ip) if ip else "",
        "started": stamp,
        "serial": "socket" if "serial0" in config else "absent",
    }
    (session / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"session {session}")
    print(f"vm {args.vmid} {name} on {node}: {firmware}, mac {mac}, ip {ip or 'unknown'}, profile {meta['profile'] or 'unknown'}")

    stop = threading.Event()
    serial_file = (session / "serial.log").open("a", encoding="utf-8", buffering=1)
    syslog_file = (session / "syslog.log").open("a", encoding="utf-8", buffering=1)

    try:
        serial = Serial(pve, node, args.vmid, _terminal_writer(serial_file))
    except SystemExit as exc:
        print(f"serial unavailable: {exc}", file=sys.stderr)
        serial = None

    threads: list[threading.Thread] = []
    if serial is not None:
        serial.connect()
        threads.append(threading.Thread(target=serial.pump, args=(stop,), daemon=True))
    if ip:
        threads.append(
            threading.Thread(target=follow, args=(SYSLOG_ROOT / ip / "latest.log", _line_writer(syslog_file), stop), daemon=True)
        )
    for thread in threads:
        thread.start()

    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=3)
        if serial is not None:
            serial.close()
        serial_file.close()
        syslog_file.close()
        meta["ended"] = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        (session / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        print(f"session kept at {session}")
    return 0


def cmd_attach(args: argparse.Namespace) -> int:
    pve = Pve(args.pve, args.token)
    node, _name = pve.locate(args.vmid)
    serial = Serial(pve, node, args.vmid, _terminal_writer(sys.stdout))
    serial.connect()
    stop = threading.Event()
    thread = threading.Thread(target=serial.pump, args=(stop,), daemon=True)
    thread.start()
    try:
        while thread.is_alive():
            thread.join(timeout=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        serial.close()
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    session = pathlib.Path(args.session)
    meta = json.loads((session / "meta.json").read_text(encoding="utf-8"))
    print(f"session {session.name}")
    print(f"  vm {meta['vmid']} {meta['name']} on {meta['node']} ({meta['firmware']}), mac {meta['mac']}, ip {meta['ip'] or 'unknown'}")
    print(f"  profile {meta['profile'] or 'unknown'}, serial {meta['serial']}, started {meta['started']}, ended {meta.get('ended', 'still running')}")
    for name in ("syslog.log", "serial.log"):
        path = session / name
        if not path.exists():
            print(f"  {name}: missing")
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        hits = [line for line in lines if ERROR_PATTERNS.search(line)]
        print(f"  {name}: {len(lines)} lines, {len(hits)} matching error patterns")
        for line in hits[: args.excerpt]:
            print(f"    {line[:200]}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pve", default=os.environ.get("PVE_HOST", DEFAULT_PVE))
    parser.add_argument("--token", default=os.environ.get("PVE_TOKEN_FILE", DEFAULT_TOKEN))
    parser.add_argument("--sessions", default=DEFAULT_SESSIONS)
    sub = parser.add_subparsers(dest="command", required=True)

    watch = sub.add_parser("watch", help="collect serial and syslog for one session")
    watch.add_argument("--vmid", type=int, required=True)
    watch.add_argument("--ip", default="", help="client address, default: from the neighbour table")
    watch.set_defaults(func=cmd_watch)

    attach = sub.add_parser("attach", help="attach to the serial console only")
    attach.add_argument("--vmid", type=int, required=True)
    attach.set_defaults(func=cmd_attach)

    report = sub.add_parser("report", help="summarise a finished session")
    report.add_argument("session")
    report.add_argument("--excerpt", type=int, default=40)
    report.set_defaults(func=cmd_report)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
