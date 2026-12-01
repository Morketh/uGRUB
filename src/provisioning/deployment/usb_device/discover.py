"""Read-only device discovery.

Discovery never mutates anything: it runs ``lsblk`` for topology and reads
``/proc`` and ``/sys`` for mount, swap and holder relationships. Both roots are
injectable so tests can build fake trees instead of touching real hardware.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from provisioning.deployment.usb_device.model import UsbDevice
from provisioning.deployment.usb_device.runner import CommandRunner
from provisioning.errors import ProvisioningError

LSBLK_COLUMNS = (
    "NAME",
    "PATH",
    "MAJ:MIN",
    "SIZE",
    "TYPE",
    "RM",
    "RO",
    "TRAN",
    "VENDOR",
    "MODEL",
    "SERIAL",
    "WWN",
    "PTTYPE",
    "FSTYPE",
    "LABEL",
    "UUID",
    "MOUNTPOINTS",
)


class DeviceNotFoundError(ProvisioningError):
    """Raised when the requested device is not present."""


@dataclass(frozen=True)
class MountEntry:
    """One mounted filesystem.

    Attributes:
        source: Device or pseudo source as reported by the kernel.
        mountpoint: Mount point.
        fstype: Filesystem type.
    """

    source: str
    mountpoint: str
    fstype: str


@dataclass
class SystemProbe:
    """Read-only view of mounts, swap and sysfs attributes.

    Attributes:
        proc_mounts: Path to the mounts table.
        proc_swaps: Path to the swap table.
        sys_block: Path to the block device sysfs root.
    """

    proc_mounts: Path = Path("/proc/mounts")
    proc_swaps: Path = Path("/proc/swaps")
    sys_block: Path = Path("/sys/block")
    _mount_cache: list[MountEntry] | None = field(default=None, repr=False, compare=False)

    def mounts(self, *, refresh: bool = False) -> list[MountEntry]:
        """Return the current mount table.

        Args:
            refresh: Drop any cached copy and re-read the file.

        Returns:
            Parsed mount entries; an unreadable table yields an empty list.
        """
        if self._mount_cache is not None and not refresh:
            return self._mount_cache
        entries: list[MountEntry] = []
        try:
            text = self.proc_mounts.read_text(encoding="utf-8", errors="replace")
        except OSError:
            self._mount_cache = entries
            return entries
        for line in text.splitlines():
            fields = line.split()
            if len(fields) < 3:
                continue
            entries.append(MountEntry(source=fields[0], mountpoint=fields[1].replace("\\040", " "), fstype=fields[2]))
        self._mount_cache = entries
        return entries

    def swaps(self) -> list[str]:
        """Return swap sources listed by the kernel."""
        try:
            text = self.proc_swaps.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        sources: list[str] = []
        for line in text.splitlines()[1:]:
            fields = line.split()
            if fields and fields[0] != "Filename":
                sources.append(fields[0])
        return sources

    def holders(self, name: str) -> list[str]:
        """Return child devices stacked on ``name`` according to sysfs."""
        directory = self.sys_block / name / "holders"
        if not directory.is_dir():
            return []
        return sorted(entry.name for entry in directory.iterdir())

    def attribute(self, name: str, attribute: str) -> str:
        """Return a sysfs attribute value, or an empty string when absent."""
        path = self.sys_block / name / attribute
        try:
            return path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return ""

    def is_mountpoint(self, path: str) -> bool:
        """Return whether an unrelated filesystem is mounted at ``path``."""
        cleaned = path.rstrip("/") or "/"
        return any(entry.mountpoint == cleaned for entry in self.mounts(refresh=True))


def parse_lsblk(text: str) -> list[UsbDevice]:
    """Parse ``lsblk -J`` output into device trees.

    Args:
        text: JSON document produced by lsblk.

    Returns:
        Top level devices with nested children.

    Raises:
        ProvisioningError: If the document is not the expected JSON shape.
    """
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProvisioningError(f"lsblk returned invalid JSON: {exc}") from exc
    devices = payload.get("blockdevices")
    if not isinstance(devices, list):
        raise ProvisioningError("lsblk JSON has no blockdevices array")
    return [_device_from_json(entry, parent="") for entry in devices]


def _device_from_json(entry: dict[str, Any], parent: str) -> UsbDevice:
    """Build a :class:`UsbDevice` from one lsblk record."""
    mountpoints = entry.get("mountpoints")
    if isinstance(mountpoints, list):
        points = tuple(str(item) for item in mountpoints if item)
    else:
        single = entry.get("mountpoint")
        points = (str(single),) if single else ()
    children = [_device_from_json(child, parent=str(entry.get("name", ""))) for child in entry.get("children", []) or []]
    return UsbDevice(
        name=str(entry.get("name", "")),
        path=str(entry.get("path", "")),
        type=str(entry.get("type", "")),
        major_minor=str(entry.get("maj:min", "") or ""),
        size_bytes=int(entry.get("size", 0) or 0),
        model=str(entry.get("model", "") or "").strip(),
        vendor=str(entry.get("vendor", "") or "").strip(),
        serial=str(entry.get("serial", "") or "").strip(),
        wwn=str(entry.get("wwn", "") or "").strip(),
        transport=str(entry.get("tran", "") or "").strip(),
        removable=bool(entry.get("rm", False)),
        read_only=bool(entry.get("ro", False)),
        partition_table=str(entry.get("pttype", "") or "").strip(),
        filesystem=str(entry.get("fstype", "") or "").strip(),
        label=str(entry.get("label", "") or "").strip(),
        uuid=str(entry.get("uuid", "") or "").strip(),
        mountpoints=points,
        parent_name=parent,
        children=children,
    )


def lsblk_argv() -> list[str]:
    """Return the lsblk argument vector used for discovery."""
    return ["lsblk", "-J", "-b", "-o", ",".join(LSBLK_COLUMNS)]


def read_devices(runner: CommandRunner) -> list[UsbDevice]:
    """Run lsblk through the runner and parse the result.

    Args:
        runner: Command runner.

    Returns:
        Top level devices.

    Raises:
        ProvisioningError: If lsblk fails.
    """
    result = runner.run(lsblk_argv(), timeout=30)
    if not result.ok:
        raise ProvisioningError(result.failure_reason())
    return parse_lsblk(result.stdout)


def discover_devices(runner: CommandRunner, probe: SystemProbe | None = None) -> list[UsbDevice]:
    """Return every whole disk on the system, read-only.

    Args:
        runner: Command runner.
        probe: Optional system probe (accepted for symmetry with inspection).

    Returns:
        Whole disks with nested partitions.
    """
    del probe
    return [device for device in read_devices(runner) if device.type == "disk"]


def find_device(devices: list[UsbDevice], selector: str) -> UsbDevice:
    """Select a device by node path, kernel name or serial.

    Args:
        devices: Discovered whole disks.
        selector: ``/dev/sdb``, ``sdb``, or a serial number.

    Returns:
        The matching device.

    Raises:
        DeviceNotFoundError: If no device matches, or the selector is ambiguous.
    """
    wanted = selector.strip()
    candidates = list(devices)
    exact = [device for device in candidates if device.path == wanted or device.name == wanted]
    if len(exact) == 1:
        return exact[0]
    serial_matches = [device for device in candidates if device.serial and device.serial == wanted]
    if len(serial_matches) == 1:
        return serial_matches[0]
    if len(serial_matches) > 1:
        raise DeviceNotFoundError(f"selector {selector!r} matches multiple devices; use a device node")
    raise DeviceNotFoundError(f"no such device: {selector}")


def inspect_device(runner: CommandRunner, probe: SystemProbe, selector: str) -> UsbDevice:
    """Discover the system and return one device, freshly enumerated.

    Args:
        runner: Command runner.
        probe: System probe.
        selector: Device node, kernel name or serial.

    Returns:
        The freshly enumerated device.
    """
    del probe
    return find_device(discover_devices(runner), selector)


def disk_name_for_source(source: str, devices: list[UsbDevice], probe: SystemProbe) -> str | None:
    """Resolve a mount or swap source to the whole disk that backs it.

    Args:
        source: Source string from ``/proc/mounts`` or ``/proc/swaps``.
        devices: Discovered whole disks.
        probe: System probe used for holder lookups.

    Returns:
        Kernel name of the backing disk, or ``None`` when it cannot be resolved.
    """
    if not source.startswith("/dev/"):
        return None
    name = source.rsplit("/", 1)[-1]
    mapping = {device.name: device for device in devices}
    if name in mapping:
        return name
    for device in devices:
        for child in device.descendants():
            if child.name == name:
                return device.name
    for holder in probe.holders(name):
        if holder in mapping:
            return holder
        for device in devices:
            for child in device.descendants():
                if child.name == holder:
                    return device.name
    return None
