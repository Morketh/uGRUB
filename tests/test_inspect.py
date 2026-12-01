"""ISO inspection tests against real ISO9660 images."""

from __future__ import annotations

from pathlib import Path

import pytest

from provisioning.errors import InspectionError
from provisioning.media.inspect import inspect_iso


def test_inspect_reads_volume_id_and_tree(debian_iso: Path) -> None:
    image = inspect_iso(debian_iso)
    assert image.volume_id.startswith("Debian 13.3.0")
    assert image.has("install.amd/vmlinuz")
    assert image.has("INSTALL.AMD/VMLINUZ")
    assert not image.has("install.amd/missing")
    assert image.size == debian_iso.stat().st_size


def test_inspect_reports_metadata_file(debian_iso: Path) -> None:
    image = inspect_iso(debian_iso)
    info = image.read_text("/.disk/info")
    assert info is not None
    assert "Trixie" in info


def test_inspect_reports_firmware_paths(debian_iso: Path) -> None:
    image = inspect_iso(debian_iso)
    assert image.has("efi/boot/bootx64.efi")
    assert image.has("isolinux/isolinux.bin")


def test_inspect_checksum_matches_file(debian_iso: Path) -> None:
    import hashlib

    image = inspect_iso(debian_iso)
    assert image.sha256() == hashlib.sha256(debian_iso.read_bytes()).hexdigest()


def test_inspect_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(InspectionError, match="not found"):
        inspect_iso(tmp_path / "absent.iso")


def test_inspect_rejects_directory(tmp_path: Path) -> None:
    with pytest.raises(InspectionError, match="not a regular file"):
        inspect_iso(tmp_path)


def test_inspect_rejects_small_file(tmp_path: Path) -> None:
    candidate = tmp_path / "tiny.iso"
    candidate.write_bytes(b"not an iso")
    with pytest.raises(InspectionError, match="too small"):
        inspect_iso(candidate)


def test_inspect_rejects_non_iso_content(tmp_path: Path) -> None:
    candidate = tmp_path / "blob.iso"
    candidate.write_bytes(b"\x00" * (64 * 1024))
    with pytest.raises(InspectionError, match="cannot read ISO9660"):
        inspect_iso(candidate)


def test_find_returns_glob_matches(debian_iso: Path) -> None:
    image = inspect_iso(debian_iso)
    assert image.find("install.*/vmlinuz") == ["install.amd/vmlinuz"]
