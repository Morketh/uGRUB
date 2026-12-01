"""Regression guards for the legacy USB provisioning behaviour.

``support_scripts/create_MBUSB.py`` is user-maintained code and is deliberately
not rewritten. These tests assert that the new backend still describes the same
partition layout, filesystem labels and GRUB installation steps, so the two
implementations cannot silently drift apart.
"""

from __future__ import annotations

import ast
from pathlib import Path

from provisioning.deployment.usb import PARTITIONS

LEGACY_SCRIPT = Path(__file__).resolve().parents[1] / "support_scripts" / "create_MBUSB.py"


def test_legacy_script_still_parses() -> None:
    ast.parse(LEGACY_SCRIPT.read_text(encoding="utf-8"))


def test_legacy_partition_sizes_match_backend() -> None:
    source = LEGACY_SCRIPT.read_text(encoding="utf-8")
    assert "+300M" in source
    assert "+500M" in source
    assert [part.size for part in PARTITIONS] == ["+300M", "+500M", ""]


def test_legacy_labels_match_backend() -> None:
    source = LEGACY_SCRIPT.read_text(encoding="utf-8")
    for label in ("EFI", "SHARED", "MULTIBOOT"):
        assert f'"{label}"' in source
    assert [part.label for part in PARTITIONS] == ["EFI", "SHARED", "MULTIBOOT"]


def test_legacy_grub_targets_match_backend() -> None:
    source = LEGACY_SCRIPT.read_text(encoding="utf-8")
    assert "--target=i386-pc" in source
    assert "--target=x86_64-efi" in source
    assert "--removable" in source


def test_legacy_partition_numbering_matches_backend() -> None:
    assert [part.number for part in PARTITIONS] == [1, 2, 3]
    assert [part.filesystem for part in PARTITIONS] == ["vfat", "ext4", "ext4"]
    assert [part.mountpoint for part in PARTITIONS] == ["/mnt/boot/efi", "/mnt/shared", "/mnt"]


def test_themes_are_still_present_for_both_targets() -> None:
    themes_root = Path(__file__).resolve().parents[1] / "grub" / "themes"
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

    workspace_root = tmp_path / "state"
    from provisioning.workspace import Workspace

    workspace = Workspace(root=workspace_root)
    workspace.ensure()
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    manifest = MediaManifest()
    manifest.add(record)
    model = build_menu_model(list(manifest.records.values()), registry, rules, "usb")
    text = render_removable_config(model, GrubOptions(theme="Stylish"), "uefi").text
    theme_dir = Path(__file__).resolve().parents[1] / "grub" / "themes" / "Stylish"
    for font in THEME_FONTS:
        assert font in text
        assert (theme_dir / font).is_file()
