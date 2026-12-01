"""Device discovery and identity parsing."""

from __future__ import annotations

import json

import pytest

from provisioning.deployment.usb_device.discover import DeviceNotFoundError, discover_devices, find_device, parse_lsblk
from provisioning.deployment.usb_device.model import GIB
from provisioning.errors import ProvisioningError
from usb_fixtures import FakeRunner, disk, lsblk_document, partition


def test_parses_topology_and_metadata() -> None:
    payload = lsblk_document(
        [
            disk(
                name="sdb",
                size=32 * GIB,
                partitions=[
                    partition("sdb", 1, 300 * 1024**2, filesystem="vfat", label="EFI", uuid="AAAA-1111"),
                    partition("sdb", 2, 500 * 1024**2, filesystem="ext4", label="SHARED", uuid="2222"),
                ],
            )
        ]
    )
    devices = parse_lsblk(json.dumps(payload))
    assert len(devices) == 1
    device = devices[0]
    assert device.path == "/dev/sdb"
    assert device.size_bytes == 32 * GIB
    assert device.removable is True
    assert device.transport == "usb"
    assert [part.name for part in device.partitions] == ["sdb1", "sdb2"]
    assert device.partitions[0].label == "EFI"
    assert device.partitions[0].sysfs_path == "/sys/block/sdb/sdb1"
    assert device.sysfs_path == "/sys/block/sdb"


def test_mountpoints_are_collected_recursively() -> None:
    payload = lsblk_document(
        [
            disk(
                name="sdb",
                partitions=[
                    partition("sdb", 1, 4 * GIB, filesystem="ext4", mounted=["/media/stick"]),
                    partition("sdb", 2, 4 * GIB, filesystem="ext4", mounted=["/media/stick/data"]),
                ],
            )
        ]
    )
    device = parse_lsblk(json.dumps(payload))[0]
    assert device.all_mountpoints() == [("sdb1", "/media/stick"), ("sdb2", "/media/stick/data")]


def test_stacked_devices_are_detected() -> None:
    payload = lsblk_document(
        [
            disk(
                name="sdb",
                children=[
                    partition("sdb", 1, 8 * GIB, filesystem="crypto_LUKS"),
                    partition("sdb", 1, 8 * GIB, kind="crypt", filesystem="ext4", mounted=["/srv"]),
                ],
            )
        ]
    )
    device = parse_lsblk(json.dumps(payload))[0]
    assert device.holds_stacked_devices() is True


def test_confirmation_token_uses_identity() -> None:
    first = parse_lsblk(json.dumps(lsblk_document([disk(name="sdb", serial="0123456789ABCDEF")])))[0]
    second = parse_lsblk(json.dumps(lsblk_document([disk(name="sdb", serial="FFEEDDCCBBAA9988")])))[0]
    assert first.confirmation_token() == "ultrafit-16g-abcdef"
    assert first.confirmation_token() != second.confirmation_token()


def test_identity_stability_requires_serial_or_wwn() -> None:
    stable = parse_lsblk(json.dumps(lsblk_document([disk(serial="X1")])))[0]
    unstable = parse_lsblk(json.dumps(lsblk_document([disk(serial="")])))[0]
    assert stable.identity.stable is True
    assert unstable.identity.stable is False


def test_invalid_json_is_rejected() -> None:
    with pytest.raises(ProvisioningError, match="invalid JSON"):
        parse_lsblk("{not json")


def test_missing_blockdevices_is_rejected() -> None:
    with pytest.raises(ProvisioningError, match="no blockdevices"):
        parse_lsblk('{"something": []}')


def test_discover_filters_to_whole_disks() -> None:
    payload = lsblk_document([disk(name="sdb"), {"name": "loop0", "path": "/dev/loop0", "type": "loop", "size": 1024}])
    runner = FakeRunner(lsblk_payloads=[payload])
    assert [device.name for device in discover_devices(runner)] == ["sdb"]


def test_find_device_by_node_name_and_serial() -> None:
    payload = lsblk_document([disk(name="sdb", serial="ABC123"), disk(name="sdc", serial="XYZ789")])
    devices = parse_lsblk(json.dumps(payload))
    assert find_device(devices, "/dev/sdc").name == "sdc"
    assert find_device(devices, "sdc").name == "sdc"
    assert find_device(devices, "XYZ789").name == "sdc"


def test_find_device_rejects_unknown() -> None:
    devices = parse_lsblk(json.dumps(lsblk_document([disk(name="sdb")])))
    with pytest.raises(DeviceNotFoundError, match="no such device"):
        find_device(devices, "/dev/sdz")
