"""Media staging: copy, checksum, protection and payload extraction."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from provisioning.errors import DuplicateMediaError, SafetyError, ValidationError
from provisioning.media.stage import StageRequest, prune, stage_media
from provisioning.workspace import Workspace


def request(iso: Path, **overrides: object) -> StageRequest:
    data = {
        "iso_path": iso,
        "target": "usb",
        "category": "production",
        "family": "debian",
        "slug": "debian-13.3.0-amd64",
        "payloads": {"kernel": "install.amd/vmlinuz", "initrd": "install.amd/initrd.gz"},
    }
    data.update(overrides)
    return StageRequest(**data)  # type: ignore[arg-type]


def test_stage_copies_iso_and_payloads(workspace: Workspace, debian_iso: Path) -> None:
    result = stage_media(workspace, request(debian_iso))
    assert result.iso_destination.is_file()
    assert result.sha256 == hashlib.sha256(debian_iso.read_bytes()).hexdigest()
    assert (result.staged_dir / "payload" / "vmlinuz").read_bytes() == b"kernel"
    assert (result.staged_dir / "payload" / "initrd.gz").read_bytes() == b"initrd"
    assert set(result.payload_paths) == {"kernel", "initrd"}


def test_stage_places_media_in_category_family_path(workspace: Workspace, debian_iso: Path) -> None:
    result = stage_media(workspace, request(debian_iso))
    relative = result.staged_dir.relative_to(workspace.root).as_posix()
    assert relative == "media/usb/production/debian/debian-13.3.0-amd64"


def test_stage_pxe_target_is_separate(workspace: Workspace, debian_iso: Path) -> None:
    usb = stage_media(workspace, request(debian_iso))
    pxe = stage_media(workspace, request(debian_iso, target="pxe"))
    assert usb.staged_dir != pxe.staged_dir
    assert (workspace.root / "media" / "pxe" / "production" / "debian").is_dir()


def test_duplicate_media_is_refused(workspace: Workspace, debian_iso: Path) -> None:
    stage_media(workspace, request(debian_iso))
    with pytest.raises(DuplicateMediaError, match="already staged"):
        stage_media(workspace, request(debian_iso))


def test_overwrite_replaces_media(workspace: Workspace, debian_iso: Path) -> None:
    stage_media(workspace, request(debian_iso))
    result = stage_media(workspace, request(debian_iso, overwrite=True))
    assert result.iso_destination.is_file()


def test_dry_run_writes_nothing(workspace: Workspace, debian_iso: Path) -> None:
    result = stage_media(workspace, request(debian_iso, dry_run=True))
    assert result.dry_run is True
    assert result.bytes_written == 0
    assert not result.staged_dir.exists()


def test_checksum_mismatch_aborts_and_cleans_up(workspace: Workspace, debian_iso: Path) -> None:
    with pytest.raises(ValidationError, match="checksum mismatch"):
        stage_media(workspace, request(debian_iso, expected_sha256="b" * 64))
    staged = workspace.media_dir("usb", "production", "debian") / "debian-13.3.0-amd64"
    assert not list(staged.glob("*.part"))


def test_missing_payload_is_rejected(workspace: Workspace, debian_iso: Path) -> None:
    with pytest.raises(ValidationError, match="not present"):
        stage_media(workspace, request(debian_iso, payloads={"kernel": "install.amd/absent"}))


def test_path_traversal_in_category_is_rejected(workspace: Workspace, debian_iso: Path) -> None:
    with pytest.raises(SafetyError, match="invalid category"):
        stage_media(workspace, request(debian_iso, category="../etc"))


def test_path_traversal_in_slug_is_rejected(workspace: Workspace, debian_iso: Path) -> None:
    with pytest.raises(SafetyError, match="invalid slug"):
        stage_media(workspace, request(debian_iso, slug=".."))


def test_missing_source_iso_is_rejected(workspace: Workspace, tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="source ISO not found"):
        stage_media(workspace, request(tmp_path / "absent.iso"))


@pytest.mark.slow
def test_pxe_staging_embeds_the_iso_in_the_initrd(workspace: Workspace, proxmox_iso: Path) -> None:
    if shutil.which("zstd") is None:
        pytest.skip("zstd is required to rebuild the initrd")
    result = stage_media(
        workspace,
        request(
            proxmox_iso,
            target="pxe",
            family="proxmox",
            slug="proxmox-9.1-amd64",
            payloads={"kernel": "boot/linux26", "initrd": "boot/initrd.img"},
            reference=True,
            initrd_iso="/proxmox.iso",
        ),
    )
    initrd = result.staged_dir / "payload" / "initrd.img"
    unpacked = subprocess.run(["zstd", "-dc", str(initrd)], capture_output=True, check=True).stdout
    assert b"proxmox.iso\0" in unpacked
    assert b"CD001" in unpacked
    assert unpacked.endswith(b"original-initramfs\n")
    assert (result.staged_dir / "payload" / "linux26").read_bytes() == b"kernel"


def test_prune_removes_staged_directory(workspace: Workspace, debian_iso: Path) -> None:
    result = stage_media(workspace, request(debian_iso))
    prune(workspace, "usb", "production", "debian", "debian-13.3.0-amd64")
    assert not result.staged_dir.exists()


def test_prune_refuses_to_escape_workspace(workspace: Workspace) -> None:
    with pytest.raises(SafetyError):
        prune(workspace, "usb", "production", "debian", "..")
