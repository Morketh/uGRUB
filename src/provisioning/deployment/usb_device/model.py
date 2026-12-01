"""Device identity model.

Identity is deliberately richer than ``/dev/sdX``: kernel names are reassigned on
re-enumeration, so authorization and revalidation compare sysfs path, major/minor,
capacity and serial or WWN instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

GIB = 1024**3


def _text(value: Any) -> str:
    """Return a stripped string for an optional JSON value."""
    if value is None:
        return ""
    return str(value).strip()


@dataclass(frozen=True)
class DeviceIdentity:
    """Immutable physical identity of a block device.

    Attributes:
        sysfs_path: Canonical sysfs path of the device.
        major_minor: Kernel major:minor pair.
        size_bytes: Capacity in bytes.
        model: Device model string.
        vendor: Device vendor string.
        serial: Serial number, empty when the device reports none.
        wwn: World wide name, empty when unavailable.
    """

    sysfs_path: str
    major_minor: str
    size_bytes: int
    model: str
    vendor: str
    serial: str
    wwn: str

    @property
    def stable(self) -> bool:
        """Return whether the identity survives re-enumeration."""
        return bool(self.serial or self.wwn)

    def describe(self) -> str:
        """Return a human readable identity summary."""
        return (
            f"{self.vendor} {self.model}".strip()
            + f" {self.size_bytes / GIB:.1f} GiB"
            + (f" serial={self.serial}" if self.serial else "")
            + (f" wwn={self.wwn}" if self.wwn else "")
            + f" sysfs={self.sysfs_path} dev={self.major_minor}"
        )


@dataclass
class UsbDevice:
    """One block device as reported by lsblk, with children.

    Attributes:
        name: Kernel name, for example ``sdb``.
        path: Device node, for example ``/dev/sdb``.
        type: lsblk type (``disk``, ``part``, ``crypt``, ``raid1`` ...).
        major_minor: Kernel major:minor pair.
        size_bytes: Capacity in bytes.
        model: Device model.
        vendor: Device vendor.
        serial: Serial number.
        wwn: World wide name.
        transport: Transport such as ``usb`` or ``nvme``.
        removable: Removable flag reported by the kernel.
        read_only: Read-only flag.
        partition_table: Partition table type.
        filesystem: Filesystem type, when present.
        label: Filesystem label.
        uuid: Filesystem UUID.
        mountpoints: Mount points attached to this node.
        parent_name: Parent kernel name, empty for whole disks.
        children: Nested devices (partitions, dm, md members).
    """

    name: str
    path: str
    type: str
    major_minor: str = ""
    size_bytes: int = 0
    model: str = ""
    vendor: str = ""
    serial: str = ""
    wwn: str = ""
    transport: str = ""
    removable: bool = False
    read_only: bool = False
    partition_table: str = ""
    filesystem: str = ""
    label: str = ""
    uuid: str = ""
    mountpoints: tuple[str, ...] = ()
    parent_name: str = ""
    children: list[UsbDevice] = field(default_factory=list)

    @property
    def sysfs_path(self) -> str:
        """Return the canonical sysfs path of this device."""
        if self.parent_name:
            return f"/sys/block/{self.parent_name}/{self.name}"
        return f"/sys/block/{self.name}"

    @property
    def identity(self) -> DeviceIdentity:
        """Return the comparable physical identity."""
        return DeviceIdentity(
            sysfs_path=self.sysfs_path,
            major_minor=self.major_minor,
            size_bytes=self.size_bytes,
            model=self.model,
            vendor=self.vendor,
            serial=self.serial,
            wwn=self.wwn,
        )

    @property
    def partitions(self) -> list[UsbDevice]:
        """Return direct partitions of this device."""
        return [child for child in self.children if child.type == "part"]

    def descendants(self) -> list[UsbDevice]:
        """Return every nested device, depth first."""
        collected: list[UsbDevice] = []
        for child in self.children:
            collected.append(child)
            collected.extend(child.descendants())
        return collected

    def all_mountpoints(self) -> list[tuple[str, str]]:
        """Return every (kernel name, mount point) pair in this subtree."""
        pairs = [(self.name, mountpoint) for mountpoint in self.mountpoints]
        for child in self.descendants():
            pairs.extend((child.name, mountpoint) for mountpoint in child.mountpoints)
        return pairs

    def holds_stacked_devices(self) -> bool:
        """Return whether dm, md, crypt or other stacked devices sit on this tree."""
        stacked = {"crypt", "raid0", "raid1", "raid5", "raid10", "dm", "lvm", "mpath"}
        return any(child.type.lower() in stacked for child in self.descendants())

    def confirmation_token(self) -> str:
        """Return the token an operator must type to authorize destruction.

        The token is derived from physical identity, so it cannot be satisfied by
        a bare ``--yes`` or by a different device of the same size.
        """
        model = re.sub(r"[^a-z0-9]+", "", (self.model or self.name).lower())[:12]
        size = f"{self.size_bytes / GIB:.0f}g"
        tail = re.sub(r"[^a-z0-9]+", "", (self.serial or self.wwn or "").lower())[-6:] or "noserial"
        return f"{model}-{size}-{tail}"

    def describe_lines(self) -> list[str]:
        """Return a multi-line description used in plans and reports."""
        identity = self.identity.describe()
        lines = [
            f"device      {self.path}",
            f"identity    {identity}",
            f"transport   {self.transport or 'unknown'}  removable={self.removable}  read_only={self.read_only}",
            f"partition   {self.partition_table or 'none'}",
        ]
        if self.mountpoints:
            lines.append(f"mounted     {', '.join(self.mountpoints)}")
        for child in self.descendants():
            detail = f"  {child.path:14s} {child.type:6s} {child.size_bytes / GIB:7.1f} GiB"
            if child.filesystem:
                detail += f" {child.filesystem}"
            if child.label:
                detail += f" label={child.label}"
            if child.uuid:
                detail += f" uuid={child.uuid}"
            if child.mountpoints:
                detail += f" mounted={','.join(child.mountpoints)}"
            lines.append(detail)
        return lines


@dataclass(frozen=True)
class StepResult:
    """Outcome of one workflow step.

    Attributes:
        index: Position in the workflow.
        description: What the step does.
        argv: Command executed, empty for pure Python steps.
        destructive: Whether the step mutates the device.
        exit_code: Command exit status, zero for pure Python steps.
        detail: Extra information such as the verified UUID.
    """

    index: int
    description: str
    argv: tuple[str, ...]
    destructive: bool
    exit_code: int
    detail: str = ""

    @property
    def ok(self) -> bool:
        """Return whether the step succeeded."""
        return self.exit_code == 0
