"""Safety gates evaluated against live system state.

The checks here are the last line of defence: they run in the execution layer,
after authorization, and are re-evaluated before every destructive phase. A
``--force`` style flag can relax media classification only; it can never relax
root, boot, swap, mounted-filesystem or identity checks.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from provisioning.deployment.usb_device.discover import SystemProbe, disk_name_for_source
from provisioning.deployment.usb_device.layout import MINIMUM_MEDIA_BYTES
from provisioning.deployment.usb_device.model import GIB, UsbDevice

SYSTEM_MOUNTPOINTS = ("/", "/boot", "/boot/efi", "/efi", "/usr", "/var", "/home")


@dataclass
class SafetyReport:
    """Result of evaluating a device against every safety rule.

    Attributes:
        device: Device the report refers to.
        problems: Blocking conditions; any entry makes the device ineligible.
        notes: Non-blocking observations.
    """

    device: UsbDevice
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def eligible(self) -> bool:
        """Return whether every blocking check passed."""
        return not self.problems

    def describe(self) -> str:
        """Return a report suitable for a terminal or a log record."""
        lines = [f"safety: {'PASS' if self.eligible else 'REFUSED'} for {self.device.path}"]
        lines.extend(f"  blocked: {problem}" for problem in self.problems)
        lines.extend(f"  note: {note}" for note in self.notes)
        return "\n".join(lines)


def check_device(
    device: UsbDevice,
    devices: list[UsbDevice],
    probe: SystemProbe,
    *,
    allow_non_removable: bool = False,
    extra_mount_root: str | None = None,
) -> SafetyReport:
    """Evaluate every safety rule for a candidate device.

    Args:
        device: Device selected for provisioning.
        devices: All freshly discovered whole disks.
        probe: System probe for mounts, swap and holders.
        allow_non_removable: Permit a fixed disk that satisfies every other rule.
        extra_mount_root: Mount root owned by this workflow, excluded from the
            mounted-descendant check once the workflow has mounted it.

    Returns:
        The safety report.
    """
    report = SafetyReport(device=device)

    if device.type != "disk":
        report.problems.append(f"{device.path} is a {device.type!r}, not a whole disk")
    if device.read_only:
        report.problems.append(f"{device.path} is read-only")
    if not device.removable and device.transport.lower() != "usb" and not allow_non_removable:
        report.problems.append(
            f"{device.path} is not positively identified as removable media "
            f"(removable={device.removable}, transport={device.transport or 'unknown'}); "
            "pass --allow-non-removable only for a fixed disk you have verified by hand"
        )
    if not device.identity.stable:
        report.problems.append(f"{device.path} reports no serial number and no WWN; identity cannot be established reliably")
    if device.size_bytes < MINIMUM_MEDIA_BYTES:
        report.problems.append(f"{device.path} is {device.size_bytes / GIB:.2f} GiB; at least 2 GiB is required")

    system_disks = _system_disks(devices, probe)
    if device.name in system_disks:
        report.problems.append(f"{device.path} backs a mounted system filesystem ({', '.join(sorted(system_disks[device.name]))})")

    swap_disks = _swap_disks(devices, probe)
    if device.name in swap_disks:
        report.problems.append(f"{device.path} backs active swap ({', '.join(sorted(swap_disks[device.name]))})")

    mounted = _mounted_descendants(device, extra_mount_root)
    if mounted:
        report.problems.append(f"{device.path} has mounted descendants: {', '.join(mounted)}")

    if device.holds_stacked_devices():
        stacked = sorted({child.name for child in device.descendants() if child.type not in {"part"}})
        report.problems.append(f"{device.path} holds stacked devices: {', '.join(stacked)}")
    for child in device.partitions:
        holders = probe.holders(child.name)
        if holders:
            report.problems.append(f"{child.path} holds device-mapper or RAID members: {', '.join(holders)}")

    if device.partition_table and device.filesystem:
        report.notes.append(f"{device.path} carries a filesystem directly on the disk; it will be destroyed")
    if device.partition_table in {"", "dos", "gpt"}:
        report.notes.append(f"existing partition table: {device.partition_table or 'none'}")
    return report


def _system_disks(devices: list[UsbDevice], probe: SystemProbe) -> dict[str, set[str]]:
    """Return a mapping of disk name to the system mountpoints it backs."""
    result: dict[str, set[str]] = {}
    for entry in probe.mounts(refresh=True):
        if entry.mountpoint not in SYSTEM_MOUNTPOINTS:
            continue
        disk = disk_name_for_source(entry.source, devices, probe)
        if disk:
            result.setdefault(disk, set()).add(entry.mountpoint)
    return result


def _swap_disks(devices: list[UsbDevice], probe: SystemProbe) -> dict[str, set[str]]:
    """Return a mapping of disk name to active swap sources it backs."""
    result: dict[str, set[str]] = {}
    for source in probe.swaps():
        disk = disk_name_for_source(source, devices, probe)
        if disk:
            result.setdefault(disk, set()).add(source)
    return result


def _mounted_descendants(device: UsbDevice, extra_mount_root: str | None) -> list[str]:
    """Return mounted mount points beneath a device, ignoring the workflow root."""
    mounted: list[str] = []
    for name, mountpoint in device.all_mountpoints():
        if extra_mount_root and (mountpoint == extra_mount_root or mountpoint.startswith(extra_mount_root.rstrip("/") + "/")):
            continue
        mounted.append(f"{name} at {mountpoint}")
    return mounted
