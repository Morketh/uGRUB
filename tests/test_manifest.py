"""Manifest serialisation and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from provisioning.errors import ValidationError
from provisioning.media.manifest import BootCapabilities, MediaManifest, MediaRecord, TargetState


def make_record(**overrides: object) -> MediaRecord:
    data = {
        "media_id": "debian-13.3.0-amd64",
        "name": "Debian 13.3.0",
        "category": "production",
        "family": "debian",
        "distro": "debian",
        "version": "13.3.0",
        "arch": "amd64",
        "handler": "debian_installer",
        "iso_filename": "debian.iso",
        "iso_size": 123,
        "sha256": "a" * 64,
        "capabilities": BootCapabilities(bios=True, uefi=True, usb=True, pxe=True, normal=True, unattended=True),
        "profiles": ["trinitycore-bnet"],
        "targets": {"usb": TargetState(staged=True, path="images/production/debian/debian", payloads={"kernel": "payload/vmlinuz"})},
        "payload_sources": {"kernel": "install.amd/vmlinuz"},
    }
    data.update(overrides)
    return MediaRecord(**data)  # type: ignore[arg-type]


def test_roundtrip(tmp_path: Path) -> None:
    manifest = MediaManifest()
    manifest.add(make_record())
    path = tmp_path / "media.json"
    manifest.save(path)
    reloaded = MediaManifest.load(path)
    assert reloaded.records["debian-13.3.0-amd64"].name == "Debian 13.3.0"
    assert reloaded.records["debian-13.3.0-amd64"].targets["usb"].payloads == {"kernel": "payload/vmlinuz"}


def test_load_absent_manifest_returns_empty(tmp_path: Path) -> None:
    assert MediaManifest.load(tmp_path / "nope.json").records == {}


def test_invalid_json_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValidationError, match="not valid JSON"):
        MediaManifest.load(path)


def test_missing_required_field_is_rejected() -> None:
    with pytest.raises(ValidationError, match="missing required fields"):
        MediaRecord.from_dict({"media_id": "x"})


def test_unknown_category_is_rejected() -> None:
    problems = make_record(category="experimental").validate({"production", "security", "diagnostics"})
    assert any("unknown category" in problem for problem in problems)


def test_invalid_checksum_is_rejected() -> None:
    problems = make_record(sha256="zz").validate()
    assert any("invalid sha256" in problem for problem in problems)


def test_path_traversal_is_rejected() -> None:
    record = make_record(targets={"usb": TargetState(staged=True, path="../../etc", payloads={})})
    problems = record.validate()
    assert any("path traversal" in problem for problem in problems)


def test_payload_escaping_media_dir_is_rejected() -> None:
    record = make_record(targets={"usb": TargetState(staged=True, path="images/x", payloads={"kernel": "/etc/passwd"})})
    problems = record.validate()
    assert any("escapes the media directory" in problem for problem in problems)


def test_media_without_firmware_is_rejected() -> None:
    record = make_record(capabilities=BootCapabilities())
    problems = record.validate()
    assert any("no boot firmware path" in problem for problem in problems)


def test_unknown_target_is_rejected() -> None:
    record = make_record(targets={"floppy": TargetState(staged=True, path="x", payloads={})})
    problems = record.validate()
    assert any("unknown deployment targets" in problem for problem in problems)


def test_eltorito_only_cannot_be_pxe() -> None:
    record = make_record(handler="eltorito_only")
    problems = record.validate()
    assert any("cannot be deployed over PXE" in problem for problem in problems)


def test_targets_are_independent() -> None:
    record = make_record()
    record.targets["pxe"] = TargetState(staged=True, path="media/pxe/production/debian/debian", payloads={})
    assert "usb" in record.targets and "pxe" in record.targets
    assert record.targets["usb"].path != record.targets["pxe"].path


def test_find_by_checksum() -> None:
    manifest = MediaManifest()
    manifest.add(make_record())
    assert manifest.find_by_checksum("a" * 64) is not None
    assert manifest.find_by_checksum("b" * 64) is None


def test_for_target_filters_staged_only() -> None:
    manifest = MediaManifest()
    manifest.add(make_record())
    assert [record.media_id for record in manifest.for_target("usb")] == ["debian-13.3.0-amd64"]
    assert manifest.for_target("pxe") == []


def test_edition_roundtrip(tmp_path: Path) -> None:
    manifest = MediaManifest()
    manifest.add(make_record(media_id="ubuntu-24.04.4-server-amd64", edition="server"))
    path = tmp_path / "media.json"
    manifest.save(path)
    reloaded = MediaManifest.load(path)
    assert reloaded.records["ubuntu-24.04.4-server-amd64"].edition == "server"


def test_records_without_an_edition_load_unchanged() -> None:
    data = make_record().to_dict()
    assert "edition" not in data
    record = MediaRecord.from_dict(data)
    assert record.edition == ""
    assert record.media_id == "debian-13.3.0-amd64"


def test_invalid_edition_slug_is_rejected() -> None:
    problems = make_record(edition="../etc").validate()
    assert any("invalid edition slug" in problem for problem in problems)


def test_auto_install_flag_round_trips_and_is_omitted_when_unset() -> None:
    plain = make_record()
    assert plain.auto_install is False
    # Older manifests carry no such key, so a plain record must not grow one.
    assert "auto_install" not in plain.to_dict()
    prepared = make_record(handler="proxmox_installer", auto_install=True)
    assert prepared.to_dict()["auto_install"] is True
    assert MediaRecord.from_dict(prepared.to_dict()).auto_install is True
