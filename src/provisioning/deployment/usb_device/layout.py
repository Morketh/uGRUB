"""USB partition layout.

The layout is the product specification inherited from the original USB script:
300 MiB EFI (FAT32), 500 MiB SHARED (ext4) and the remaining capacity as
MULTIBOOT (ext4). It lives here so the deployment backend and the physical
workflow cannot drift apart.
"""

from __future__ import annotations

from dataclasses import dataclass

MIB = 1024 * 1024
MINIMUM_MEDIA_BYTES = 2 * 1024 * MIB
MINIMUM_EFI_BYTES = 250 * MIB
MINIMUM_SHARED_BYTES = 450 * MIB
MINIMUM_ROOT_BYTES = 1024 * MIB


@dataclass(frozen=True)
class PartitionSpec:
    """One partition in the USB layout.

    Attributes:
        number: Partition number on the device.
        size: fdisk size expression, or an empty string for the rest of the device.
        fstype: fdisk partition type hex code.
        filesystem: Filesystem created on the partition.
        label: Filesystem label.
        mountpoint: Mount point relative to the workflow mount root.
        minimum_bytes: Lower bound used when verifying the created size.
    """

    number: int
    size: str
    fstype: str
    filesystem: str
    label: str
    mountpoint: str
    minimum_bytes: int


PARTITIONS: tuple[PartitionSpec, ...] = (
    PartitionSpec(1, "+300M", "c", "vfat", "EFI", "boot/efi", MINIMUM_EFI_BYTES),
    PartitionSpec(2, "+500M", "83", "ext4", "SHARED", "shared", MINIMUM_SHARED_BYTES),
    PartitionSpec(3, "", "83", "ext4", "MULTIBOOT", ".", MINIMUM_ROOT_BYTES),
)

EFI_PARTITION, SHARED_PARTITION, ROOT_PARTITION = PARTITIONS


def partition_suffix(device_name: str) -> str:
    """Return the separator used between disk and partition names."""
    if device_name and device_name[-1].isdigit():
        return "p"
    return ""


def partition_paths(device_path: str) -> dict[str, str]:
    """Return the expected partition paths keyed by filesystem label.

    Args:
        device_path: Whole disk path, for example ``/dev/sdb``.

    Returns:
        Mapping of label to partition device node.
    """
    suffix = partition_suffix(device_path.rsplit("/", 1)[-1])
    return {spec.label: f"{device_path}{suffix}{spec.number}" for spec in PARTITIONS}


def fdisk_script() -> str:
    """Return the fdisk input that creates the three-partition layout.

    The payload is fed on stdin; it is never interpolated into a shell command.
    """
    return "o\nn\np\n1\n\n+300M\nt\nc\nn\np\n2\n\n+500M\nn\np\n3\n\n\nw\n"


def filesystem_command(spec: PartitionSpec, partition: str) -> list[str]:
    """Return the mkfs argument vector for a partition.

    Args:
        spec: Partition specification.
        partition: Partition device node.

    Returns:
        Argument vector for ``mkfs.vfat`` or ``mkfs.ext4``.
    """
    if spec.filesystem == "vfat":
        return ["mkfs.vfat", "-F", "32", "-n", spec.label, partition]
    return ["mkfs.ext4", "-F", "-L", spec.label, partition]


def mountpoint_for(mount_root: str, spec: PartitionSpec) -> str:
    """Return the absolute mount point for a partition.

    Args:
        mount_root: Workflow owned mount root.
        spec: Partition specification.

    Returns:
        Absolute mount point.
    """
    if spec.mountpoint == ".":
        return mount_root
    return f"{mount_root.rstrip('/')}/{spec.mountpoint}"
