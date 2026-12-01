"""USB layout invariants.

The three-partition layout is a product specification: 300 MiB EFI (FAT32),
500 MiB SHARED (ext4) and the remainder as MULTIBOOT (ext4), with GRUB installed
for both firmware. These tests pin the values that the deployment backend, the
physical workflow and the generated menus all depend on.
"""

from __future__ import annotations

from pathlib import Path

from provisioning.deployment.usb import PARTITIONS
from provisioning.deployment.usb_device.layout import (
    EFI_PARTITION,
    ROOT_PARTITION,
    SHARED_PARTITION,
    fdisk_script,
    filesystem_command,
    partition_paths,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_partition_sizes_and_labels() -> None:
    assert [(part.number, part.size, part.label) for part in PARTITIONS] == [
        (1, "+300M", "EFI"),
        (2, "+500M", "SHARED"),
        (3, "", "MULTIBOOT"),
    ]


def test_partition_filesystems_and_types() -> None:
    assert [part.filesystem for part in PARTITIONS] == ["vfat", "ext4", "ext4"]
    assert [part.fstype for part in PARTITIONS] == ["c", "83", "83"]


def test_partition_mountpoints_are_relative_to_the_workflow_root() -> None:
    assert [part.mountpoint for part in PARTITIONS] == ["boot/efi", "shared", "."]


def test_named_partition_aliases_point_at_the_layout() -> None:
    assert EFI_PARTITION is PARTITIONS[0]
    assert SHARED_PARTITION is PARTITIONS[1]
    assert ROOT_PARTITION is PARTITIONS[2]


def test_fdisk_script_creates_three_partitions() -> None:
    script = fdisk_script()
    assert script.startswith("o\n")
    assert "+300M" in script
    assert "+500M" in script
    assert script.count("n\n") == 3
    assert "t\nc\n" in script
    assert script.endswith("w\n")


def test_partition_paths_for_ata_and_nvme() -> None:
    assert partition_paths("/dev/sdb") == {"EFI": "/dev/sdb1", "SHARED": "/dev/sdb2", "MULTIBOOT": "/dev/sdb3"}
    assert partition_paths("/dev/nvme0n1") == {"EFI": "/dev/nvme0n1p1", "SHARED": "/dev/nvme0n1p2", "MULTIBOOT": "/dev/nvme0n1p3"}


def test_filesystem_commands_are_argument_vectors() -> None:
    assert filesystem_command(EFI_PARTITION, "/dev/sdb1") == ["mkfs.vfat", "-F", "32", "-n", "EFI", "/dev/sdb1"]
    assert filesystem_command(ROOT_PARTITION, "/dev/sdb3") == ["mkfs.ext4", "-F", "-L", "MULTIBOOT", "/dev/sdb3"]


def test_themes_are_present_for_menu_generation() -> None:
    themes_root = REPO_ROOT / "grub" / "themes"
    themes = sorted(path.name for path in themes_root.iterdir() if path.is_dir())
    assert themes == ["Slaze", "Stylish", "Tela", "Vimix"]
    for theme in themes:
        assert (themes_root / theme / "theme.txt").is_file()
        assert (themes_root / theme / "dejavu_32.pf2").is_file()


def test_generated_menu_references_existing_theme_files(tmp_path: Path, debian_iso: Path, rules, registry) -> None:  # noqa: ANN001
    from helpers import ingest
    from provisioning.grub.generate import THEME_FONTS, GrubOptions, render_removable_config
    from provisioning.grub.model import build_menu_model
    from provisioning.media.manifest import MediaManifest
    from provisioning.workspace import Workspace

    workspace = Workspace(root=tmp_path / "state")
    workspace.ensure()
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    manifest = MediaManifest()
    manifest.add(record)
    model = build_menu_model(list(manifest.records.values()), registry, rules, "usb")
    text = render_removable_config(model, GrubOptions(theme="Stylish"), "uefi").text
    theme_dir = REPO_ROOT / "grub" / "themes" / "Stylish"
    for font in THEME_FONTS:
        assert font in text
        assert (theme_dir / font).is_file()
