"""Safety gates: every rule that must refuse a device."""

from __future__ import annotations

import json
from pathlib import Path

from provisioning.deployment.usb_device.discover import parse_lsblk
from provisioning.deployment.usb_device.model import GIB
from provisioning.deployment.usb_device.safety import check_device
from usb_fixtures import disk, lsblk_document, partition, system_probe


def devices_from(*records: dict) -> list:  # noqa: ANN002, ANN201
    return parse_lsblk(json.dumps(lsblk_document(list(records))))


def test_removable_media_with_stable_identity_passes(tmp_path: Path) -> None:
    devices = devices_from(disk(name="sdb"))
    probe = system_probe(tmp_path, sys_blocks=["sdb"])
    report = check_device(devices[0], devices, probe)
    assert report.eligible is True
    assert report.problems == []


def test_root_disk_is_refused(tmp_path: Path) -> None:
    root_disk = disk(
        name="nvme0n1", transport="nvme", removable=False, serial="NVME1", partitions=[partition("nvme0n1", 2, 400 * GIB, filesystem="ext4", mounted=["/"])]
    )
    devices = devices_from(root_disk)
    probe = system_probe(tmp_path, mounts=[("/dev/nvme0n1p2", "/", "ext4")])
    report = check_device(devices[0], devices, probe)
    assert report.eligible is False
    assert any("mounted system filesystem" in problem for problem in report.problems)


def test_boot_disk_is_refused(tmp_path: Path) -> None:
    candidate = disk(name="sdb", partitions=[partition("sdb", 1, 300 * 1024**2, filesystem="vfat", mounted=["/boot/efi"])])
    devices = devices_from(candidate)
    probe = system_probe(tmp_path, mounts=[("/dev/sdb1", "/boot/efi", "vfat")])
    report = check_device(devices[0], devices, probe)
    assert any("/boot/efi" in problem for problem in report.problems)


def test_force_cannot_bypass_system_disk(tmp_path: Path) -> None:
    root_disk = disk(name="nvme0n1", transport="nvme", removable=False, serial="NVME1", partitions=[partition("nvme0n1", 2, 400 * GIB, mounted=["/"])])
    devices = devices_from(root_disk)
    probe = system_probe(tmp_path, mounts=[("/dev/nvme0n1p2", "/", "ext4")])
    report = check_device(devices[0], devices, probe, allow_non_removable=True)
    assert report.eligible is False
    assert any("mounted system filesystem" in problem for problem in report.problems)


def test_active_swap_is_refused(tmp_path: Path) -> None:
    candidate = disk(name="sdb", partitions=[partition("sdb", 2, 2 * GIB, filesystem="swap")])
    devices = devices_from(candidate)
    probe = system_probe(tmp_path, swaps=["/dev/sdb2"])
    report = check_device(devices[0], devices, probe)
    assert any("active swap" in problem for problem in report.problems)


def test_mounted_descendant_is_refused(tmp_path: Path) -> None:
    candidate = disk(name="sdb", partitions=[partition("sdb", 1, 4 * GIB, filesystem="ext4", mounted=["/media/stick"])])
    devices = devices_from(candidate)
    probe = system_probe(tmp_path)
    report = check_device(devices[0], devices, probe)
    assert any("mounted descendants" in problem for problem in report.problems)


def test_workflow_owned_mount_root_is_ignored(tmp_path: Path) -> None:
    candidate = disk(name="sdb", partitions=[partition("sdb", 3, 8 * GIB, filesystem="ext4", mounted=["/mnt/ugrub"])])
    devices = devices_from(candidate)
    probe = system_probe(tmp_path)
    report = check_device(devices[0], devices, probe, extra_mount_root="/mnt/ugrub")
    assert report.eligible is True


def test_device_holder_is_refused(tmp_path: Path) -> None:
    candidate = disk(name="sdb", partitions=[partition("sdb", 1, 8 * GIB, filesystem="crypto_LUKS")])
    devices = devices_from(candidate)
    probe = system_probe(tmp_path, holders={"sdb1": ["dm-0"]}, sys_blocks=["sdb", "sdb1"])
    report = check_device(devices[0], devices, probe)
    assert any("device-mapper or RAID" in problem for problem in report.problems)


def test_stacked_child_is_refused(tmp_path: Path) -> None:
    candidate = disk(
        name="sdb",
        children=[partition("sdb", 1, 8 * GIB, filesystem="crypto_LUKS"), partition("sdb", 1, 8 * GIB, kind="crypt")],
    )
    devices = devices_from(candidate)
    probe = system_probe(tmp_path)
    report = check_device(devices[0], devices, probe)
    assert any("stacked devices" in problem for problem in report.problems)


def test_unstable_identity_is_refused(tmp_path: Path) -> None:
    candidate = disk(name="sdb", serial="", model="")
    candidate["wwn"] = None
    devices = devices_from(candidate)
    probe = system_probe(tmp_path)
    report = check_device(devices[0], devices, probe)
    assert any("identity cannot be established" in problem for problem in report.problems)


def test_undersized_device_is_refused(tmp_path: Path) -> None:
    devices = devices_from(disk(name="sdb", size=1 * GIB))
    probe = system_probe(tmp_path)
    report = check_device(devices[0], devices, probe)
    assert any("at least 2 GiB" in problem for problem in report.problems)


def test_non_removable_fixed_disk_requires_explicit_opt_in(tmp_path: Path) -> None:
    candidate = disk(name="sdb", removable=False, transport="sata")
    devices = devices_from(candidate)
    probe = system_probe(tmp_path)
    assert check_device(devices[0], devices, probe).eligible is False
    assert check_device(devices[0], devices, probe, allow_non_removable=True).eligible is True


def test_read_only_device_is_refused(tmp_path: Path) -> None:
    candidate = disk(name="sdb")
    candidate["ro"] = True
    devices = devices_from(candidate)
    probe = system_probe(tmp_path)
    report = check_device(devices[0], devices, probe)
    assert any("read-only" in problem for problem in report.problems)


def test_partition_node_is_refused(tmp_path: Path) -> None:
    candidate = partition("sdb", 1, 8 * GIB)
    devices = devices_from(candidate)
    probe = system_probe(tmp_path)
    report = check_device(devices[0], devices, probe)
    assert any("not a whole disk" in problem for problem in report.problems)
