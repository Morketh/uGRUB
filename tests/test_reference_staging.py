"""Reference-based PXE staging: payloads only, ISO stays on the source repository."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from provisioning.api.application import ProvisioningApplication
from provisioning.api.media import MediaService
from provisioning.api.menus import MenuService, grub_options
from provisioning.api.pxe import PxeService
from provisioning.deployment.pxe import PxeBackend
from provisioning.errors import ValidationError
from provisioning.grub.generate import GrubOptions, render_network_config
from provisioning.grub.model import build_menu_model
from provisioning.media.manifest import BootCapabilities, MediaManifest, MediaRecord, TargetState
from provisioning.media.stage import StageRequest, stage_media
from provisioning.workspace import Workspace


def request(iso: Path, workspace: Workspace, *, reference: bool, target: str = "pxe", **overrides: object) -> StageRequest:
    data = {
        "iso_path": iso,
        "target": target,
        "category": "production",
        "family": "debian",
        "slug": "debian-13.3.0-amd64",
        "payloads": {"kernel": "install.amd/vmlinuz", "initrd": "install.amd/initrd.gz"},
        "reference": reference,
    }
    data.update(overrides)
    return StageRequest(**data)  # type: ignore[arg-type]


def test_reference_staging_does_not_copy_the_iso(workspace: Workspace, debian_iso: Path) -> None:
    result = stage_media(workspace, request(debian_iso, workspace, reference=True))
    assert result.iso_mode == "reference"
    assert result.iso_destination is None
    assert result.bytes_written == 0
    assert result.source_iso == str(debian_iso)
    assert list(result.staged_dir.glob("*.iso")) == []
    assert (result.staged_dir / "payload" / "vmlinuz").read_bytes() == b"kernel"
    assert (result.staged_dir / "payload" / "initrd.gz").read_bytes() == b"initrd"


def test_reference_staging_records_the_source_checksum(workspace: Workspace, debian_iso: Path) -> None:
    result = stage_media(workspace, request(debian_iso, workspace, reference=True))
    expected = hashlib.sha256(debian_iso.read_bytes()).hexdigest()
    assert result.sha256 == expected


def test_reference_staging_verifies_an_expected_checksum(workspace: Workspace, debian_iso: Path) -> None:
    good = hashlib.sha256(debian_iso.read_bytes()).hexdigest()
    result = stage_media(workspace, request(debian_iso, workspace, reference=True, expected_sha256=good))
    assert result.sha256 == good
    with pytest.raises(ValidationError, match="checksum mismatch"):
        stage_media(workspace, request(debian_iso, workspace, reference=True, expected_sha256="b" * 64, overwrite=True))


def test_reference_staging_rejects_a_missing_source(workspace: Workspace, tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="source ISO not found"):
        stage_media(workspace, request(tmp_path / "absent.iso", workspace, reference=True))


def test_reference_staging_rejects_an_unreadable_source(workspace: Workspace, tmp_path: Path, debian_iso: Path) -> None:
    locked = tmp_path / "locked.iso"
    locked.write_bytes(debian_iso.read_bytes())
    locked.chmod(0o000)
    try:
        if os.access(locked, os.R_OK):  # pragma: no cover - only when running as root
            pytest.skip("permissions are not enforced for this user")
        with pytest.raises(ValidationError, match="not readable"):
            stage_media(workspace, request(locked, workspace, reference=True))
    finally:
        locked.chmod(0o644)


def test_copy_staging_still_copies_for_usb(workspace: Workspace, debian_iso: Path) -> None:
    result = stage_media(workspace, request(debian_iso, workspace, reference=False, target="usb"))
    assert result.iso_mode == "copy"
    assert result.iso_destination is not None
    assert result.iso_destination.is_file()
    assert result.source_iso == ""
    assert result.bytes_written == debian_iso.stat().st_size


def test_media_add_keeps_pxe_iso_out_of_the_store(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    app = ProvisioningApplication(repo_root, tmp_path / "state")
    service = MediaService(app)
    result = service.add(debian_iso, ("pxe",))
    staged = Path(result.staged_paths["pxe"])
    assert list(staged.glob("*.iso")) == []
    record = app.manifest.records[result.media_id]
    state = record.targets["pxe"]
    assert state.iso_mode == "reference"
    assert state.source_iso == str(debian_iso.resolve())
    assert state.staged is True
    assert service.storage_requirement(("pxe",)) == 0


def test_media_add_still_copies_for_usb(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    app = ProvisioningApplication(repo_root, tmp_path / "state")
    result = MediaService(app).add(debian_iso, ("usb",))
    staged = Path(result.staged_paths["usb"])
    assert (staged / debian_iso.name).is_file()
    record = app.manifest.records[result.media_id]
    assert record.targets["usb"].iso_mode == "copy"
    assert record.targets["usb"].source_iso == ""


def test_media_add_both_targets_splits_the_modes(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    app = ProvisioningApplication(repo_root, tmp_path / "state")
    service = MediaService(app)
    result = service.add(debian_iso, ("usb", "pxe"))
    record = app.manifest.records[result.media_id]
    assert record.targets["usb"].iso_mode == "copy"
    assert record.targets["pxe"].iso_mode == "reference"
    assert service.storage_requirement(("usb",)) == debian_iso.stat().st_size
    assert service.storage_requirement(("pxe",)) == 0
    view = service.views()[0]
    assert view.pxe_is_reference is True
    assert view.source_iso == str(debian_iso.resolve())


def test_manifest_roundtrip_preserves_reference_fields(tmp_path: Path) -> None:
    record = MediaRecord(
        media_id="debian-13.3.0-amd64",
        name="Debian 13.3.0",
        category="production",
        family="debian",
        distro="debian",
        version="13.3.0",
        arch="amd64",
        handler="debian_installer",
        iso_filename="debian.iso",
        targets={
            "pxe": TargetState(
                staged=True,
                path="media/pxe/production/debian/x",
                payloads={"kernel": "payload/vmlinuz"},
                iso_mode="reference",
                source_iso="/srv/nas/iso/debian.iso",
            )
        },
    )
    manifest = MediaManifest()
    manifest.add(record)
    path = tmp_path / "media.json"
    manifest.save(path)
    loaded = MediaManifest.load(path)
    state = loaded.records["debian-13.3.0-amd64"].targets["pxe"]
    assert state.iso_mode == "reference"
    assert state.source_iso == "/srv/nas/iso/debian.iso"


def test_manifest_without_reference_fields_still_loads(tmp_path: Path) -> None:
    path = tmp_path / "legacy.json"
    path.write_text(
        '{"version": 1, "records": [{"media_id": "debian-13.3.0-amd64", "name": "Debian", "category": "production", '
        '"family": "debian", "distro": "debian", "version": "13.3.0", "arch": "amd64", "handler": "debian_installer", '
        '"iso_filename": "debian.iso", "targets": {"pxe": {"staged": true, "path": "media/pxe/production/debian/x", '
        '"payloads": {}}}}]}',
        encoding="utf-8",
    )
    state = MediaManifest.load(path).records["debian-13.3.0-amd64"].targets["pxe"]
    assert state.iso_mode == "copy"
    assert state.source_iso == ""


def test_manifest_rejects_reference_without_source(tmp_path: Path) -> None:
    record = MediaRecord(
        media_id="x",
        name="x",
        category="production",
        family="debian",
        distro="debian",
        version="1",
        arch="amd64",
        handler="debian_installer",
        iso_filename="x.iso",
        targets={"pxe": TargetState(staged=True, path="media/pxe/x", iso_mode="reference")},
    )
    problems = record.validate()
    assert any("needs a source_iso" in problem for problem in problems)


def test_manifest_rejects_unknown_iso_mode() -> None:
    record = MediaRecord(
        media_id="x",
        name="x",
        category="production",
        family="debian",
        distro="debian",
        version="1",
        arch="amd64",
        handler="debian_installer",
        iso_filename="x.iso",
        targets={"pxe": TargetState(staged=True, path="media/pxe/x", iso_mode="symlink")},
    )
    assert any("unknown iso_mode" in problem for problem in record.validate())


def test_pxe_menu_fetches_the_original_iso_when_served(tmp_path: Path, kali_iso: Path) -> None:
    record = MediaRecord(
        media_id="kali-2025.2-amd64",
        name="Kali 2025.2",
        category="security",
        family="debian",
        distro="kali",
        version="2025.2",
        arch="amd64",
        handler="debian_live",
        iso_filename=kali_iso.name,
        capabilities=BootCapabilities(bios=True, uefi=True, usb=False, pxe=True, normal=True),
        targets={
            "pxe": TargetState(
                staged=True,
                path="media/pxe/security/debian/kali-2025.2-amd64",
                payloads={"kernel": "payload/vmlinuz", "initrd": "payload/initrd.img"},
                iso_mode="reference",
                source_iso=str(kali_iso),
            )
        },
    )
    from provisioning.media.detect import ClassificationRules
    from provisioning.profiles.load import ProfileRegistry

    repo_root = Path(__file__).resolve().parents[1]
    rules = ClassificationRules.load(repo_root / "config")
    registry = ProfileRegistry.load(repo_root)
    model = build_menu_model([record], registry, rules, "pxe")
    options = GrubOptions(iso_base_url="http://192.168.2.104/iso", iso_mount=str(kali_iso.parent))
    text = render_network_config(model, options, "uefi").combined_text()
    assert f"fetch=http://192.168.2.104/iso/{kali_iso.name}" in text


def test_pxe_menu_omits_fetch_without_a_served_repository(tmp_path: Path, kali_iso: Path) -> None:
    record = MediaRecord(
        media_id="kali-2025.2-amd64",
        name="Kali",
        category="security",
        family="debian",
        distro="kali",
        version="2025.2",
        arch="amd64",
        handler="debian_live",
        iso_filename=kali_iso.name,
        capabilities=BootCapabilities(bios=True, uefi=True, usb=False, pxe=True, normal=True),
        targets={"pxe": TargetState(staged=True, path="media/pxe/x", payloads={"kernel": "payload/vmlinuz"}, iso_mode="reference", source_iso=str(kali_iso))},
    )
    from provisioning.media.detect import ClassificationRules
    from provisioning.profiles.load import ProfileRegistry

    repo_root = Path(__file__).resolve().parents[1]
    model = build_menu_model([record], ProfileRegistry.load(repo_root), ClassificationRules.load(repo_root / "config"), "pxe")
    text = render_network_config(model, GrubOptions(), "uefi").text
    assert "fetch=" not in text


def test_pxe_plan_warns_about_reference_media(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    app = ProvisioningApplication(repo_root, tmp_path / "state")
    MediaService(app).add(debian_iso, ("pxe",))
    plan = MenuService(app).plan("pxe", grub_options(app))
    assert any("mirror in the preseed" in warning for warning in plan.warnings)


def test_pxe_plan_warns_when_a_live_root_is_fetched_from_the_iso(repo_root: Path, tmp_path: Path, kali_iso: Path, monkeypatch) -> None:  # noqa: ANN001
    from provisioning.api.application import PxeSettings

    app = ProvisioningApplication(repo_root, tmp_path / "state")
    served = PxeSettings(sources_mount=str(kali_iso.parent), sources_http_prefix="/iso")
    monkeypatch.setattr(type(app), "settings", property(lambda self: served))
    MediaService(app).add(kali_iso, ("pxe",))
    plan = MenuService(app).plan("pxe", grub_options(app))
    assert any("fetched from the original ISO over HTTP" in warning for warning in plan.warnings)


def test_pxe_diagnostics_report_reference_sources(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    app = ProvisioningApplication(repo_root, tmp_path / "state")
    MediaService(app).add(debian_iso, ("pxe",))
    checks = {check.check_id: check for check in PxeService(app).diagnostics()}
    assert checks["iso-sources"].status == "pass"
    assert "readable" in checks["iso-sources"].detail


def test_pxe_diagnostics_flag_a_vanished_source(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    app = ProvisioningApplication(repo_root, tmp_path / "state")
    result = MediaService(app).add(debian_iso, ("pxe",))
    record = app.manifest.records[result.media_id]
    record.targets["pxe"].source_iso = str(tmp_path / "gone.iso")
    app.manifest.add(record)
    app.save_manifest()
    checks = {check.check_id: check for check in PxeService(app).diagnostics()}
    assert checks["iso-sources"].status == "fail"
    assert "missing" in checks["iso-sources"].detail


def test_pxe_backend_never_requires_a_staged_iso(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    app = ProvisioningApplication(repo_root, tmp_path / "state")
    MediaService(app).add(debian_iso, ("pxe",))
    options = grub_options(app)
    plan = MenuService(app).plan("pxe", options)
    assert plan.validate() == []
    assert not any("missing" in problem for problem in plan.problems)
    backend = PxeBackend()
    written = backend.apply(plan, app.workspace.root, dry_run=True)
    assert written


def test_debian_pxe_boot_fetches_the_served_iso_when_available(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    """A netinst booted over PXE needs a media source; the served ISO is it."""
    app = ProvisioningApplication(repo_root, tmp_path / "state")
    from provisioning.api.application import PxeSettings

    served = PxeSettings(http_base="192.168.2.104", sources_mount=str(debian_iso.parent), sources_http_prefix="/iso")
    original = type(app).settings
    type(app).settings = property(lambda self: served)
    try:
        MediaService(app).add(debian_iso, ("pxe",))
        service = MenuService(app)
        text = service.preview("pxe", "uefi", grub_options(app))
    finally:
        type(app).settings = original
    debian_lines = [line for line in text.splitlines() if "linux (http" in line and "/payload/vmlinuz" in line]
    assert debian_lines
    for line in debian_lines:
        assert f"fetch=http://192.168.2.104/iso/{debian_iso.name}" in line
        assert "iso-scan" not in line
    preseed = service.profiles.preview("trinitycore-bnet").preseed
    # The mirror is pinned by the shared sources fragment (archive snapshot), so
    # assert a mirror is declared rather than naming one host here.
    assert "d-i mirror/http/hostname string " in preseed
    assert "d-i mirror/http/directory string /" in preseed
    assert "preseed/url=" in text


def test_ubuntu_casper_live_entry_can_fetch_the_iso(repo_root: Path, tmp_path: Path, ubuntu_iso: Path, monkeypatch) -> None:  # noqa: ANN001
    """Live media without an extracted squashfs can fetch the original ISO when served."""
    from provisioning.api.application import PxeSettings

    app = ProvisioningApplication(repo_root, tmp_path / "state")
    served = PxeSettings(http_base="192.168.2.104", sources_mount=str(ubuntu_iso.parent), sources_http_prefix="/iso")
    monkeypatch.setattr(type(app), "settings", property(lambda self: served))
    MediaService(app).add(ubuntu_iso, ("pxe",))
    text = MenuService(app).preview("pxe", "uefi", grub_options(app))
    assert f"fetch=http://192.168.2.104/iso/{ubuntu_iso.name}" in text


def test_live_media_refused_when_neither_served_nor_extracted(repo_root: Path, tmp_path: Path, ubuntu_iso: Path) -> None:
    app = ProvisioningApplication(repo_root, tmp_path / "state")
    with pytest.raises(ValidationError, match="sources"):
        MediaService(app).add(ubuntu_iso, ("pxe",))
