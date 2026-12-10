#!/usr/bin/env python3
"""Drive health for the Proxmox nodes, exposed to Zabbix agent 2 as passive checks.

Why this exists instead of the stock SMART template: Debian's zabbix-agent2 7.0.22 build
ships a SMART plugin that resolves `smartctl` by itself, ignores `Plugins.Smart.Path`
entirely (the string is not even in the binary), and runs it as the unprivileged `zabbix`
user. Every `smart.disk.*` item therefore returned
"failed to execute smartctl" and the host showed empty drive charts.

This script reads smartctl JSON directly, through the same sudo route the rest of the
hardware monitoring uses, and reduces it to a handful of numeric items that are worth
alerting on: health, temperature, age, reallocated/pending sectors, media errors.

    zbx-smart.py discovery
    zbx-smart.py get '<device>:<type>:<metric>'
    zbx-smart.py --refresh        # refresh the cache (root cron)
    zbx-smart.py --test

Note that smartctl reports through a bit-mask exit status: a disk behind a RAID controller
routinely exits non-zero (4 or 8) while emitting complete JSON. The output is parsed
whenever it is JSON, and the exit status is ignored.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import time

# /run is tmpfs: a reboot empties it, and an empty cache at boot is what started the
# stampede (see `main`). /var/lib survives the reboot.
CACHE = os.environ.get("ZBX_SMART_CACHE", "/var/lib/zbx-smart/cache.json")
CACHE_MAX_AGE = 3600          # serve stale up to an hour; past that report no data, never collect inline
SCAN = re.compile(r"^(/\S+)\s+-d\s+(\S+)")

# metric -> (description, unit, json extractor)
def _attr(table, ident):
    """ATA attribute raw value by attribute id."""
    for a in table or []:
        if str(a.get("id")) == str(ident):
            return (a.get("raw") or {}).get("value")
    return None


# Controller types smartctl reports for a plain attached disk. Passing any of these as
# `-d` forces a degraded protocol path that returns neither smart_status nor temperature
# (measured on an HGST SATA disk: `-d scsi` gave passed=None, temp=0), so they are dropped
# and smartctl auto-detects instead.
GENERIC_TYPES = {"scsi", "sat", "ata", "auto"}

# health must never be guessed: absent smart_status means "unknown", not "failing".
def _health(j):
    if "smart_status" not in j:
        return None
    return 1 if (j["smart_status"] or {}).get("passed") else 0


METRICS = {
    "health": ("SMART overall health", "", _health),
    "temp": ("temperature", "°C", lambda j: (j.get("temperature") or {}).get("current")),
    "hours": ("power-on hours", "h", lambda j: (j.get("power_on_time") or {}).get("hours")),
    "realloc": ("reallocated sectors", "", lambda j: _attr((j.get("ata_smart_attributes") or {}).get("table"), 5)
                                                   or j.get("scsi_reallocated_sector_count")),
    "pending": ("pending sectors", "", lambda j: _attr((j.get("ata_smart_attributes") or {}).get("table"), 197)
                                                   or j.get("scsi_grown_defect_list")),
    "media": ("uncorrected media errors", "", lambda j: ((j.get("scsi_error_counter_log") or {})
                                                        .get("read") or {}).get("total_uncorrected_errors")),
    "defects": ("grown defect list", "", lambda j: j.get("scsi_grown_defect_list")),
}


def _run(cmd: list[str]) -> str:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout


def devices() -> list[dict[str, str]]:
    """What smartctl can see, as (device, controller-type) pairs."""
    raw = _run(["sudo", "-n", "/usr/sbin/smartctl", "--scan"])
    found, seen = [], set()
    for line in raw.splitlines():
        m = SCAN.match(line.strip())
        if not m:
            continue
        device, devtype = m.group(1), m.group(2)
        key = (device, devtype)
        if key in seen:
            continue
        seen.add(key)
        found.append({"device": device, "type": devtype})
    return found


def read_one(device: str, devtype: str) -> dict[str, object]:
    """One smartctl JSON blob, trimmed to the metrics we publish."""
    args = ["sudo", "-n", "/usr/sbin/smartctl", "-j", "-a", device]
    if devtype not in GENERIC_TYPES:
        args += ["-d", devtype]
    raw = _run(args)
    if not raw.strip().startswith("{"):
        return {}
    try:
        blob = json.loads(raw)
    except ValueError:
        return {}
    out: dict[str, object] = {}
    for metric, (_label, _unit, extract) in METRICS.items():
        try:
            value = extract(blob)
        except Exception:      # noqa: BLE001 - a malformed field must not kill the poll
            value = None
        if isinstance(value, (int, float)):
            out[metric] = value
        # a 0 °C reading is "the disk did not report", not a measurement
        if metric == "temp" and out.get(metric) == 0:
            out.pop(metric)
    # SATA disks behind a plain controller answer SMART but expose no ATA attribute table,
    # so the sector/error counters are absent rather than zero (a megaraid passthrough does
    # expose them). Publishing 0 for "counter not present" keeps the graphs complete and
    # leaves `health` as the authoritative signal; it deliberately does not hide a drive
    # that stops answering, because then `health` disappears too.
    if "health" in out:
        for counter in ("realloc", "pending", "media", "defects"):
            out.setdefault(counter, 0)
    return out


def collect() -> dict[str, dict[str, object]]:
    cache: dict[str, dict[str, object]] = {}
    for dev in devices():
        values = read_one(dev["device"], dev["type"])
        if values:
            cache[f"{dev['device']}|{dev['type']}"] = values
    return cache


def write_cache(data: dict[str, dict[str, object]]) -> None:
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    tmp = f"{CACHE}.{os.getpid()}"
    with open(tmp, "w") as fh:
        json.dump(data, fh)
    os.chmod(tmp, 0o644)
    os.replace(tmp, CACHE)


def read_cache() -> dict[str, dict[str, object]] | None:
    try:
        if time.time() - os.path.getmtime(CACHE) > CACHE_MAX_AGE:
            return None
        with open(CACHE) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: zbx-smart.py discovery|get|--refresh|--test", file=sys.stderr)
        return 2

    command = argv[1]

    if command == "--refresh":
        lock = os.open("/run/zbx-smart.lock", os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("another refresh is running, skipping", file=sys.stderr)
            return 0
        data = collect()
        try:
            write_cache(data)
        except OSError as exc:
            print(f"cannot write {CACHE}: {exc}", file=sys.stderr)
            return 1
        print(f"cached {len(data)} device(s)", file=sys.stderr)
        return 0

    # A passive item is polled with the server's 3 s timeout: collecting here means every
    # poll runs a full sweep, dozens run at once, and smartctl starves the controller until
    # all of them time out and the cache stays empty. Only --refresh collects.
    cached = read_cache()

    if command == "discovery":
        if cached:
            entries = []
            for key in sorted(cached):
                device, devtype = key.rsplit("|", 1)
                entries.append({"{#DEVICE}": device, "{#TYPE}": devtype,
                                "{#LABEL}": f"{devtype} ({device})"})
        else:
            # --scan is cheap; it keeps the discovered items from being lost while the cache
            # is still cold.
            entries = [{"{#DEVICE}": d["device"], "{#TYPE}": d["type"],
                        "{#LABEL}": f"{d['type']} ({d['device']})"} for d in devices()]
        print(json.dumps({"data": entries}))
        return 0

    if command == "get":
        # "|" is rejected by Zabbix in item key parameters; ":" is accepted.
        if len(argv) < 3 or argv[2].count(":") != 2:
            print("usage: zbx-smart.py get '<device>:<type>:<metric>'", file=sys.stderr)
            return 2
        device, devtype, metric = argv[2].split(":")
        values = (cached or {}).get(f"{device}|{devtype}")
        if values is None or metric not in values:
            # stderr becomes the item's error message; an empty one reads as
            # "Value of type string is not suitable for value type numeric".
            print(f"no {metric} for {device} {devtype} (cache {'cold' if cached is None else 'miss'})", file=sys.stderr)
            return 1
        print(f"{values[metric]:g}")
        return 0

    if command == "--test":
        data = cached or collect()
        for key in sorted(data):
            device, devtype = key.rsplit("|", 1)
            parts = ", ".join(f"{m}={data[key][m]:g}" for m in METRICS if m in data[key])
            print(f"{devtype:12s} {device:14s} {parts}")
        print(f"{len(data)} device(s)", file=sys.stderr)
        return 0

    print(f"unknown command {command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
