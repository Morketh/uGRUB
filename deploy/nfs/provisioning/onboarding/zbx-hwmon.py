#!/usr/bin/env python3
"""Expose lm-sensors and IPMI readings as Zabbix low-level discovery plus item values.

The Proxmox nodes can only be polled (they have no route to the Zabbix server), so every
reading is delivered through Zabbix agent 2 user parameters:

    hwmon.discovery           -> {"data": [{"{#ID}": ..., "{#LABEL}": ..., "{#CLASS}": ...}]}
    hwmon.value[<{#ID}>]      -> the reading as a number

Two sources are merged because neither covers a server completely:

  * lm-sensors reads /sys/class/hwmon (CPU package and core temperatures, ACPI power)
  * ipmitool reads the BMC (ambient/inlet temperature, fan RPM, voltages)

`ipmitool` needs root; grant it through sudoers for the agent user. `sensors` and the
JSON parser need no privileges. Both are optional: whichever is missing is skipped, so the
discovery never fails the whole poll.

Usage:
    zbx-hwmon.py discovery
    zbx-hwmon.py get 'lm:coretemp-isa-0000/Core 0:temp2_input'
    zbx-hwmon.py --test        # human-readable dump of everything found
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time

# Zabbix polls a passive item with the server's 3 s timeout by default, and `ipmitool sdr`
# on a 112-sensor BMC can take longer than that on a loaded node. A root cron job refreshes
# this cache every minute; the agent then only reads a small file.
CACHE = os.environ.get("ZBX_HWMON_CACHE", "/run/zbx-hwmon.json")
CACHE_MAX_AGE = 150

# lm-sensors feature name -> (class, unit)
LM_CLASSES = {
    "temp": ("temp", "°C"),
    "fan": ("fan", "rpm"),
    "in": ("volt", "V"),
    "power": ("power", "W"),
    "curr": ("current", "A"),
    "energy": ("energy", "J"),
    "humidity": ("humidity", "%"),
}

# ipmitool reading unit text -> (class, unit)
IPMI_UNITS = {
    "degrees C": ("temp", "°C"),
    "RPM": ("fan", "rpm"),
    "Volts": ("volt", "V"),
    "Watts": ("power", "W"),
    "Amps": ("current", "A"),
    "%": ("percent", "%"),
}

LM_KEY = re.compile(r"^([a-z]+)\d+_input$")
IPMI_READING = re.compile(r"^\s*(-?[\d.]+)\s+(.+?)\s*$")
SAFE = re.compile(r"[^A-Za-z0-9._:@/-]+")


def _run(cmd: list[str]) -> str:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=25, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 else ""


def _slug(text: str) -> str:
    """Keep item keys parseable: drop anything Zabbix would quote badly."""
    return SAFE.sub("_", text).strip("_")


def from_lm_sensors() -> list[dict[str, object]]:
    raw = _run(["sensors", "-j"])
    if not raw.strip():
        return []
    try:
        tree = json.loads(raw)
    except ValueError:
        return []

    found: list[dict[str, object]] = []
    for adapter, chips in tree.items():
        if not isinstance(chips, dict):
            continue
        for chip, readings in chips.items():
            if not isinstance(readings, dict):
                continue
            for feature, value in readings.items():
                match = LM_KEY.match(feature)
                if not match or not isinstance(value, (int, float)):
                    continue
                kind = match.group(1)
                if kind not in LM_CLASSES:
                    continue
                cls, units = LM_CLASSES[kind]
                found.append(
                    {
                        "id": _slug(f"lm:{adapter}/{chip}:{feature}"),
                        "label": f"{chip} {feature}",
                        "adapter": adapter,
                        "class": cls,
                        "units": units,
                        "value": float(value),
                    }
                )
    return found


def from_ipmi() -> list[dict[str, object]]:
    raw = _run(["sudo", "-n", "ipmitool", "sdr"])
    if not raw.strip():
        return []

    found: list[dict[str, object]] = []
    for line in raw.splitlines():
        fields = [part.strip() for part in line.split("|")]
        # `ipmitool sdr` prints "name | value | status"; `sdr type <t>` inserts the sensor
        # id and entity before the reading. Accept both, and skip the many discrete
        # sensors ("0x01", "State Deasserted", "disabled") that carry no measurement.
        if len(fields) >= 5:
            name, status, text = fields[0], fields[2], fields[4]
        elif len(fields) == 3:
            name, status, text = fields[0], fields[2], fields[1]
        else:
            continue
        if status != "ok" or not name:
            continue
        reading = IPMI_READING.match(text)
        if not reading:
            continue
        unit_text = reading.group(2).strip()
        if unit_text not in IPMI_UNITS:
            continue
        cls, units = IPMI_UNITS[unit_text]
        found.append(
            {
                "id": _slug(f"ipmi:{name}"),
                "label": f"IPMI {name}",
                "class": cls,
                "units": units,
                "value": float(reading.group(1)),
            }
        )
    return found


def _disambiguate(readings: list[dict[str, object]]) -> list[dict[str, object]]:
    """Make labels unique when the same chip+feature exists under several adapters.

    A two-socket board exposes `coretemp-isa-0000` and `coretemp-isa-0001`, each with its
    own "Core 0 temp2_input". The ids differ (the adapter is part of the id) but the labels
    did not, so two graphs carried the same name with different numbers - which reads as a
    duplicate. Only the colliding labels get the adapter prefix, so single-socket hosts and
    the BMC readings keep their short names.
    """
    counts: dict[str, int] = {}
    for reading in readings:
        counts[str(reading["label"])] = counts.get(str(reading["label"]), 0) + 1
    for reading in readings:
        adapter = reading.pop("adapter", None)
        if adapter and counts.get(str(reading["label"]), 0) > 1:
            reading["label"] = f"{adapter} {reading['label']}"
    return readings


def collect() -> list[dict[str, object]]:
    """Merge both sources. IPMI last so an lm-sensors label wins on an identical name."""
    merged: dict[str, dict[str, object]] = {}
    for reading in from_lm_sensors() + from_ipmi():
        merged[str(reading["id"])] = reading
    return _disambiguate(list(merged.values()))


def read_cache() -> list[dict[str, object]] | None:
    try:
        if time.time() - os.path.getmtime(CACHE) > CACHE_MAX_AGE:
            return None
        with open(CACHE) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def write_cache(readings: list[dict[str, object]]) -> None:
    """Atomic replace: readers must never see a half-written file."""
    tmp = f"{CACHE}.{os.getpid()}"
    with open(tmp, "w") as fh:
        json.dump(readings, fh)
    os.chmod(tmp, 0o644)
    os.replace(tmp, CACHE)


def current_readings() -> list[dict[str, object]]:
    cached = read_cache()
    if cached is not None:
        return cached
    return collect()


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: zbx-hwmon.py discovery | get <id> | --test", file=sys.stderr)
        return 2

    command = argv[1]

    if command == "--refresh":
        fresh = collect()
        try:
            write_cache(fresh)
        except OSError as exc:
            print(f"cannot write cache {CACHE}: {exc}", file=sys.stderr)
            return 1
        print(f"cached {len(fresh)} readings", file=sys.stderr)
        return 0

    readings = current_readings()

    if command == "--test":
        for reading in readings:
            print(f"{reading['id']:60s} {reading['value']:>9.2f} {reading['units']}")
        print(f"{len(readings)} readings", file=sys.stderr)
        return 0

    if command == "discovery":
        print(
            json.dumps(
                {
                    "data": [
                        {
                            "{#ID}": r["id"],
                            "{#LABEL}": r["label"],
                            "{#CLASS}": r["class"],
                            "{#UNITS}": r["units"],
                        }
                        for r in readings
                    ]
                }
            )
        )
        return 0

    if command == "get":
        if len(argv) < 3:
            print("usage: zbx-hwmon.py get <id>", file=sys.stderr)
            return 2
        wanted = argv[2]
        for reading in readings:
            if reading["id"] == wanted:
                print(f"{reading['value']:g}")
                return 0
        # Zabbix treats an unsupported item as an error; an empty line is a failed poll
        # without spamming the server log with "not supported".
        return 1

    print(f"unknown command: {command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
