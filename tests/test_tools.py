"""Standalone tool images: chainloaded from ``config/tools.toml``."""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers import ingest
from provisioning.api.menus import load_tools
from provisioning.errors import ValidationError
from provisioning.grub.generate import GrubOptions, render_network_config, render_removable_config
from provisioning.grub.model import build_menu_model
from provisioning.media.detect import ClassificationRules
from provisioning.media.manifest import MediaManifest
from provisioning.profiles.load import ProfileRegistry
from provisioning.workspace import Workspace

MEMTEST = ("diagnostics", "utility")
UEFI_LABEL = "MemTest86 11.7 (UEFI)"
BIOS_LABEL = "MemTest86 4.3.7 (Legacy BIOS)"


def tool_config(directory: Path, *, loader: str = "chainloader") -> Path:
    """Write a minimal tools configuration and return the directory."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "tools.toml").write_text(
        f'''[tools.memtest86]
label = "MemTest86"
category = "{MEMTEST[0]}"
family = "{MEMTEST[1]}"
path = "diagnostics/utility/memtest86"

[tools.memtest86.entries.uefi]
label = "{UEFI_LABEL}"
loader = "{loader}"
file = "BOOTX64.efi"
firmware = "uefi"

[tools.memtest86.entries.bios]
label = "{BIOS_LABEL}"
loader = "linux16"
file = "memtest"
firmware = "bios"
''',
        encoding="utf-8",
    )
    return directory


def render(
    workspace: Workspace,
    debian_iso: Path,
    rules: ClassificationRules,
    registry: ProfileRegistry,
    *,
    target: str,
    firmware: str,
    tools: tuple,
) -> str:  # noqa: ANN401
    """Render one menu with the given tools attached."""
    record = ingest(workspace, debian_iso, rules, registry, (target,))
    manifest = MediaManifest()
    manifest.add(record)
    model = build_menu_model(list(manifest.records.values()), registry, rules, target, tools=tools)
    if target == "pxe":
        return render_network_config(model, GrubOptions(http_base="192.168.2.104", tftp_server="192.168.2.104"), firmware).combined_text()
    return render_removable_config(model, GrubOptions(), firmware).combined_text()


def test_pxe_menu_offers_each_image_only_on_the_firmware_it_boots(
    workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry, tmp_path: Path
) -> None:
    """A UEFI application must not appear in the BIOS menu and vice versa."""
    tools = load_tools(tool_config(tmp_path / "config"))
    uefi = render(workspace, debian_iso, rules, registry, target="pxe", firmware="uefi", tools=tools)
    bios = render(workspace, debian_iso, rules, registry, target="pxe", firmware="bios", tools=tools)

    assert f'menuentry "{UEFI_LABEL}"' in uefi
    assert "chainloader (http,192.168.2.104)/media/pxe/diagnostics/utility/memtest86/BOOTX64.efi" in uefi
    assert "linux16" not in uefi
    assert BIOS_LABEL not in uefi

    assert f'menuentry "{BIOS_LABEL}"' in bios
    assert "insmod (tftp,192.168.2.104)/grub/i386-pc/linux16.mod" in bios
    assert bios.index("insmod (tftp,") < bios.index("linux16 (http,")
    assert "linux16 (http,192.168.2.104)/media/pxe/diagnostics/utility/memtest86/memtest" in bios
    assert "insmod (tftp," not in uefi
    assert "chainloader" not in bios
    assert UEFI_LABEL not in bios


def test_tool_images_sit_in_the_diagnostics_category_above_install_media(
    workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry, tmp_path: Path
) -> None:
    """Tools land under Diagnostics and Recovery, after Production."""
    tools = load_tools(tool_config(tmp_path / "config"))
    record = ingest(workspace, debian_iso, rules, registry, ("pxe",))
    manifest = MediaManifest()
    manifest.add(record)
    model = build_menu_model(list(manifest.records.values()), registry, rules, "pxe", tools=tools)

    categories = [category.category for category in model.categories]
    assert categories == ["production", "diagnostics"]
    diagnostics = model.categories[1]
    assert diagnostics.label == "Diagnostics and Recovery"
    assert [family.family for family in diagnostics.families] == ["utility"]
    assert [distro.label for distro in diagnostics.families[0].distros] == ["MemTest86"]
    assert [entry.label for entry in diagnostics.families[0].distros[0].entries] == [UEFI_LABEL, BIOS_LABEL]


def test_usb_menu_chainloads_tool_images_from_the_boot_partition(
    workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry, tmp_path: Path
) -> None:
    """Removable media carries the images next to the configuration."""
    tools = load_tools(tool_config(tmp_path / "config"))
    text = render(workspace, debian_iso, rules, registry, target="usb", firmware="uefi", tools=tools)
    assert "chainloader ($root)/boot/grub/tools/diagnostics/utility/memtest86/BOOTX64.efi" in text


def test_tools_config_refuses_an_unknown_loader(tmp_path: Path) -> None:
    """A typo in the loader would produce an unbootable entry, so it is rejected."""
    config = tool_config(tmp_path / "config", loader="chainloadx")
    with pytest.raises(ValidationError, match="unknown loader"):
        load_tools(config)


def test_shipped_tools_config_declares_memtest_for_both_firmwares() -> None:
    """The repository configuration ships one image per firmware."""
    tools = load_tools(Path(__file__).resolve().parents[1] / "config")
    assert [node.label for node in tools] == ["MemTest86+"]
    entries = {entry.firmware: entry for entry in tools[0].entries}
    assert set(entries) == {"uefi", "bios"}
    assert entries["uefi"].loader == "chainloader"
    assert entries["uefi"].path.endswith("memtest64.efi")
    assert entries["bios"].loader == "linux16"
    assert entries["bios"].path.endswith("memtest64.bin")
