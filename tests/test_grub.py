"""GRUB menu model and renderers."""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers import ingest
from provisioning.errors import ValidationError
from provisioning.grub.generate import GrubOptions, render_network_config, render_removable_config, validate_rendered
from provisioning.grub.model import UNATTENDED_LABEL, build_menu_model
from provisioning.media.detect import ClassificationRules
from provisioning.media.manifest import MediaManifest
from provisioning.profiles.load import ProfileRegistry
from provisioning.workspace import Workspace


def usb_model(record, registry: ProfileRegistry, rules: ClassificationRules):  # noqa: ANN001, ANN201
    manifest = MediaManifest()
    manifest.add(record)
    return build_menu_model(list(manifest.records.values()), registry, rules, "usb")


def pxe_model(record, registry: ProfileRegistry, rules: ClassificationRules):  # noqa: ANN001, ANN201
    manifest = MediaManifest()
    manifest.add(record)
    return build_menu_model(list(manifest.records.values()), registry, rules, "pxe")


def test_usb_bios_render(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    rendered = render_removable_config(usb_model(record, registry, rules), GrubOptions(uuid="ABCD-1234"), "bios")
    assert rendered.problems == []
    assert "search --no-floppy --fs-uuid --set=root ABCD-1234" in rendered.text
    assert "linux (loop)/install.amd/vmlinuz" in rendered.text
    assert "http," not in rendered.text
    assert "insmod efi_gop" not in rendered.text


def test_usb_uefi_render_uses_label_without_uuid(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    rendered = render_removable_config(usb_model(record, registry, rules), GrubOptions(), "uefi")
    assert "search --no-floppy --label --set=root MULTIBOOT" in rendered.text
    assert "insmod efi_gop" in rendered.text


def test_usb_theme_references_are_preserved(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    text = render_removable_config(usb_model(record, registry, rules), GrubOptions(theme="Tela"), "uefi").text
    assert "set theme=($root)/boot/grub/themes/Tela/theme.txt" in text
    assert "loadfont ($root)/boot/grub/themes/Tela/dejavu_32.pf2" in text


def test_pxe_render_has_http_and_no_uuid(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    rendered = render_network_config(pxe_model(record, registry, rules), GrubOptions(http_base="192.168.2.104:8080"), "uefi")
    assert rendered.problems == []
    assert "insmod http" in rendered.text
    assert "linux (http,192.168.2.104:8080)/media/pxe/production/debian/debian-13.3.0-amd64/payload/vmlinuz" in rendered.text
    assert "--fs-uuid" not in rendered.text
    assert "--label" not in rendered.text


def test_pxe_preseed_url_is_a_real_url(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    text = render_network_config(pxe_model(record, registry, rules), GrubOptions(), "bios").text
    assert "preseed/url=http://192.168.2.104:8080/preseed/collective-server.cfg" in text
    assert "(http," not in text.split("preseed/url=")[1].split("\n")[0]


def test_categories_and_families_nest(workspace: Workspace, debian_iso: Path, kali_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    manifest = MediaManifest()
    manifest.add(ingest(workspace, debian_iso, rules, registry, ("usb",)))
    manifest.add(ingest(workspace, kali_iso, rules, registry, ("usb",)))
    model = build_menu_model(list(manifest.records.values()), registry, rules, "usb")
    assert [category.category for category in model.categories] == ["production", "security"]
    assert model.categories[1].label == "Security"
    assert model.categories[0].families[0].label == "Debian"


def test_unattended_entries_come_from_the_registry(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    model = pxe_model(record, registry, rules)
    entries = [entry for family in model.categories[0].families for distro in family.distros for entry in distro.entries]
    unattended = [entry for entry in entries if entry.kind == "unattended"]
    assert {entry.profile_id for entry in unattended} == set(registry.ids())
    assert {entry.label for entry in unattended} == {registry.get(profile_id).label for profile_id in registry.ids()}
    text = render_network_config(model, GrubOptions(), "uefi").text
    assert UNATTENDED_LABEL in text


def test_media_not_staged_for_target_is_suppressed(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    model = build_menu_model([record], registry, rules, "pxe")
    assert model.entry_count == 0
    assert model.suppressed[0][1] == "not staged for pxe"


def test_unsupported_handler_is_suppressed_with_reason(workspace: Workspace, windows_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, windows_iso, rules, registry, ("usb",))
    model = build_menu_model([record], registry, rules, "usb")
    assert model.entry_count == 0
    assert "no menu-capable boot payload" in model.suppressed[0][1]


def test_missing_payload_is_rejected_by_renderer(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    record.targets["pxe"].path = ""
    with pytest.raises(ValidationError, match="no staged path"):
        render_network_config(pxe_model(record, registry, rules), GrubOptions(), "uefi")


def test_wrong_target_model_is_rejected(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    with pytest.raises(ValueError, match="requires a pxe model"):
        render_network_config(usb_model(record, registry, rules), GrubOptions(), "uefi")
    with pytest.raises(ValueError, match="requires a usb model"):
        render_removable_config(pxe_model(record, registry, rules), GrubOptions(), "uefi")


def test_unknown_firmware_is_rejected(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    with pytest.raises(ValueError, match="unknown firmware"):
        render_removable_config(usb_model(record, registry, rules), GrubOptions(), "coreboot")


def test_rendered_output_has_provenance_header(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    assert render_network_config(pxe_model(record, registry, rules), GrubOptions(), "bios").text.startswith("# Generated by ugrpc")
    assert render_removable_config(usb_model(record, registry, rules), GrubOptions(), "bios").text.startswith("# Generated by ugrpc")


def test_validate_rendered_rejects_wrong_target_tokens() -> None:
    from provisioning.grub.generate import RenderedMenu

    bad_usb = RenderedMenu(text="# header\nlinux (http,1.2.3.4)/x\n", target="usb", firmware="uefi")
    assert any("network HTTP device" in problem for problem in validate_rendered(bad_usb))
    bad_pxe = RenderedMenu(text="# header\nsearch --no-floppy --fs-uuid --set=root ABCD\n", target="pxe", firmware="uefi")
    assert any("USB UUID reference" in problem for problem in validate_rendered(bad_pxe))
