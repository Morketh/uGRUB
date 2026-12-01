"""Cross-target invariants: one manifest, two independent backends."""

from __future__ import annotations

from pathlib import Path

from helpers import ingest
from provisioning.grub.generate import GrubOptions, render_network_config, render_removable_config
from provisioning.grub.model import build_menu_model
from provisioning.media.detect import ClassificationRules
from provisioning.media.manifest import MediaManifest
from provisioning.media.stage import StageRequest, stage_media
from provisioning.profiles.load import ProfileRegistry
from provisioning.workspace import Workspace


def test_same_manifest_renders_both_targets(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    manifest = MediaManifest()
    manifest.add(record)

    usb = build_menu_model(list(manifest.records.values()), registry, rules, "usb")
    pxe = build_menu_model(list(manifest.records.values()), registry, rules, "pxe")
    assert usb.entry_count == pxe.entry_count
    assert [category.category for category in usb.categories] == [category.category for category in pxe.categories]

    usb_text = render_removable_config(usb, GrubOptions(), "uefi").combined_text()
    pxe_text = render_network_config(pxe, GrubOptions(), "uefi").combined_text()
    assert usb_text.count("menuentry") == pxe_text.count("menuentry")
    assert "/images/production/debian" in usb_text
    assert "/media/pxe/production/debian" in pxe_text
    assert "(http," not in usb_text
    assert "--fs-uuid" not in pxe_text


def test_adding_to_usb_does_not_touch_pxe(
    workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry, tmp_path: Path
) -> None:
    pxe_root = workspace.root / "media" / "pxe"
    before = sorted(path.relative_to(pxe_root) for path in pxe_root.rglob("*")) if pxe_root.exists() else []
    ingest(workspace, debian_iso, rules, registry, ("usb",))
    after = sorted(path.relative_to(pxe_root) for path in pxe_root.rglob("*")) if pxe_root.exists() else []
    assert before == after


def test_failure_in_one_target_leaves_the_other_intact(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    from provisioning.errors import ValidationError

    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    assert record.targets["usb"].staged is True
    try:
        stage_media(
            workspace,
            StageRequest(iso_path=debian_iso, target="pxe", category="production", family="debian", slug="debian-13.3.0-amd64", payloads={"kernel": "nope"}),
        )
    except ValidationError:
        pass
    assert record.targets.get("pxe") is None
    assert (workspace.root / record.targets["usb"].path.replace("images/", "media/usb/")).is_dir()


def test_registry_profiles_render_in_both_targets(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    manifest = MediaManifest()
    manifest.add(record)
    usb_text = render_removable_config(build_menu_model(list(manifest.records.values()), registry, rules, "usb"), GrubOptions(), "bios").combined_text()
    pxe_text = render_network_config(build_menu_model(list(manifest.records.values()), registry, rules, "pxe"), GrubOptions(), "bios").combined_text()
    for profile_id in registry.ids():
        assert f"boot/grub/preseed/{profile_id}.cfg" in usb_text
        assert f"/preseed/{profile_id}.cfg" in pxe_text
