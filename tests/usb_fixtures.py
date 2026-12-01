"""Fixtures for USB device tests.

Nothing here touches a real block device: lsblk is replaced by injected JSON,
blkid by injected text, sysfs and /proc by files under a temporary directory.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from provisioning.deployment.usb_device.discover import SystemProbe
from provisioning.deployment.usb_device.runner import CommandResult

GIB = 1024**3


class FakeRunner:
    """Command runner that records calls and replays scripted results."""

    def __init__(
        self,
        lsblk_payloads: list[dict[str, Any]] | None = None,
        blkid: dict[str, str] | None = None,
        failures: dict[str, CommandResult] | None = None,
        findmnt: Callable[[Sequence[str]], str] | None = None,
    ) -> None:
        """Configure the fake runner.

        Args:
            lsblk_payloads: Successive lsblk documents; the last one repeats.
            blkid: Mapping of partition path to ``blkid -o export`` output.
            failures: Mapping of command name to a canned failure result.
            findmnt: Callable returning the mount source for a findmnt argv.
        """
        self.calls: list[tuple[str, ...]] = []
        self.stdin: list[str | None] = []
        self._payloads = lsblk_payloads or []
        self._blkid = blkid or {}
        self._failures = failures or {}
        self._findmnt = findmnt
        self._lsblk_index = 0

    def run(self, argv: Sequence[str], *, timeout: int = 300, stdin_text: str | None = None) -> CommandResult:
        """Record a call and return the scripted result."""
        del timeout
        call = tuple(argv)
        self.calls.append(call)
        self.stdin.append(stdin_text)
        command = call[0]
        if command in self._failures:
            return self._failures[command]
        if command == "lsblk":
            payload = self._payloads[min(self._lsblk_index, len(self._payloads) - 1)]
            self._lsblk_index += 1
            return CommandResult(call, 0, json.dumps(payload), "")
        if command == "blkid":
            return CommandResult(call, 0, self._blkid.get(call[-1], ""), "")
        if command == "findmnt":
            source = self._findmnt(call) if self._findmnt else ""
            return CommandResult(call, 0, source + "\n" if source else "", "")
        return CommandResult(call, 0, "", "")

    def commands(self) -> list[str]:
        """Return the command names in call order."""
        return [call[0] for call in self.calls]

    def called_with(self, command: str) -> list[tuple[str, ...]]:
        """Return every invocation of a command."""
        return [call for call in self.calls if call[0] == command]


def disk(
    name: str = "sdb",
    size: int = 16 * GIB,
    *,
    removable: bool = True,
    transport: str = "usb",
    serial: str = "0123456789ABCDEF",
    model: str = "Ultra Fit",
    vendor: str = "SanDisk",
    partition_table: str = "dos",
    partitions: list[dict[str, Any]] | None = None,
    mounted: Sequence[str] = (),
    children: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build an lsblk record for a whole disk."""
    record: dict[str, Any] = {
        "name": name,
        "path": f"/dev/{name}",
        "maj:min": "8:16",
        "size": size,
        "type": "disk",
        "rm": removable,
        "ro": False,
        "tran": transport,
        "vendor": vendor,
        "model": model,
        "serial": serial,
        "wwn": None,
        "pttype": partition_table,
        "fstype": None,
        "label": None,
        "uuid": None,
        "mountpoints": list(mounted),
    }
    nested = partitions if partitions is not None else []
    if children:
        nested = children
    if nested:
        record["children"] = nested
    return record


def partition(
    parent: str,
    index: int,
    size: int,
    *,
    filesystem: str | None = None,
    label: str | None = None,
    uuid: str | None = None,
    mounted: Sequence[str] = (),
    kind: str = "part",
) -> dict[str, Any]:
    """Build an lsblk record for a partition."""
    separator = "p" if parent and parent[-1].isdigit() else ""
    return {
        "name": f"{parent}{separator}{index}",
        "path": f"/dev/{parent}{separator}{index}",
        "maj:min": f"8:{16 + index}",
        "size": size,
        "type": kind,
        "rm": False,
        "ro": False,
        "tran": None,
        "vendor": "",
        "model": "",
        "serial": "",
        "wwn": None,
        "pttype": None,
        "fstype": filesystem,
        "label": label,
        "uuid": uuid,
        "mountpoints": list(mounted),
    }


def lsblk_document(disks: list[dict[str, Any]]) -> dict[str, Any]:
    """Wrap disk records in the lsblk JSON envelope."""
    return {"blockdevices": disks}


def system_probe(
    tmp_path: Path,
    *,
    mounts: Sequence[tuple[str, str, str]] = (("/dev/nvme0n1p2", "/", "ext4"),),
    swaps: Sequence[str] = (),
    holders: dict[str, Sequence[str]] | None = None,
    sys_blocks: Sequence[str] = (),
    extra_mount_root: str | None = None,
) -> SystemProbe:
    """Create a probe backed by fake /proc and /sys trees.

    Args:
        tmp_path: Temporary directory that hosts the fake trees.
        mounts: (source, mountpoint, fstype) tuples.
        swaps: Swap sources.
        holders: Mapping of device name to stacked child names.
        sys_blocks: Device names that should exist under the fake sysfs root.
        extra_mount_root: Additional mount point that must be reported as mounted.

    Returns:
        A system probe pointing at the fake trees.
    """
    proc = tmp_path / "proc"
    proc.mkdir(parents=True, exist_ok=True)
    mounts_path = proc / "mounts"
    lines = [f"{source} {target} {fstype} rw 0 0" for source, target, fstype in mounts]
    if extra_mount_root:
        lines.append(f"/dev/sdb1 {extra_mount_root} ext4 rw 0 0")
    lines.extend(
        [
            "proc /proc proc rw 0 0",
            "sysfs /sys sysfs rw 0 0",
            "tmpfs /run tmpfs rw 0 0",
        ]
    )
    mounts_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    swaps_path = proc / "swaps"
    swap_lines = ["Filename Type Size Used Priority"] + [f"{source} partition 0 0 -2" for source in swaps]
    swaps_path.write_text("\n".join(swap_lines) + "\n", encoding="utf-8")

    sys_block = tmp_path / "sys" / "block"
    sys_block.mkdir(parents=True, exist_ok=True)
    for name in sys_blocks:
        (sys_block / name).mkdir(exist_ok=True)
    for name, children in (holders or {}).items():
        directory = sys_block / name / "holders"
        directory.mkdir(parents=True, exist_ok=True)
        for child in children:
            (directory / child).mkdir()
    return SystemProbe(proc_mounts=mounts_path, proc_swaps=swaps_path, sys_block=sys_block)


def staged_tree(root: Path) -> list[Path]:
    """Create the minimal artifacts the workflow verifies after staging."""
    written: list[Path] = []
    for relative in ("boot/grub/grub.cfg", "boot/grub/i386-pc/moddep.lst", "boot/efi/EFI/BOOT/BOOTX64.EFI"):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("stub\n", encoding="utf-8")
        written.append(path)
    return written
