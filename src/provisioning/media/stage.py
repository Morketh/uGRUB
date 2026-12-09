"""Filesystem staging shared by both deployment targets.

Staging copies a source ISO into the workspace and extracts the boot payloads a
target needs. It refuses to overwrite, refuses paths that escape the workspace,
and removes partial output when checksum verification fails.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from provisioning.errors import DuplicateMediaError, SafetyError, ValidationError
from provisioning.log import get_logger
from provisioning.workspace import Workspace

LOG = get_logger("media.stage")
CHUNK = 1 << 20


@dataclass
class StageRequest:
    """Inputs for staging one media item.

    Attributes:
        iso_path: Source image.
        target: ``usb`` or ``pxe``.
        category: Menu category.
        family: OS family.
        slug: Directory name for the media item.
        expected_sha256: Checksum to verify after copy, empty to compute.
        payloads: Mapping of payload role to path inside the ISO9660 tree.
        dry_run: Plan the copy without touching the filesystem.
        overwrite: Replace an existing staged copy.
        reference: Keep the ISO where it is and store only the extracted
            payloads plus a reference to the source path.
        initrd_iso: In-initrd path that must hold the whole source ISO, empty
            when the initrd finds its media itself.
    """

    iso_path: Path
    target: str
    category: str
    family: str
    slug: str
    expected_sha256: str = ""
    payloads: dict[str, str] = field(default_factory=dict)
    dry_run: bool = False
    overwrite: bool = False
    reference: bool = False
    initrd_iso: str = ""


@dataclass
class StageResult:
    """Outcome of a staging operation.

    Attributes:
        staged_dir: Directory holding the staged media.
        iso_destination: Copied ISO path, ``None`` for reference-backed media.
        sha256: Checksum of the source ISO.
        payload_paths: Mapping of payload role to staged path relative to ``staged_dir``.
        dry_run: Whether the operation was a plan only.
        bytes_written: Bytes copied, zero for a dry run or a reference.
        iso_mode: ``copy`` or ``reference``.
        source_iso: Absolute source path for reference-backed media.
    """

    staged_dir: Path
    iso_destination: Path | None
    sha256: str
    payload_paths: dict[str, str]
    dry_run: bool
    bytes_written: int
    iso_mode: str = "copy"
    source_iso: str = ""


def stage_media(workspace: Workspace, request: StageRequest) -> StageResult:
    """Stage a source ISO and its boot payloads for one target.

    Args:
        workspace: Destination workspace.
        request: Staging inputs.

    Returns:
        The staging outcome.

    Raises:
        SafetyError: If the destination escapes the workspace.
        DuplicateMediaError: If media is already staged and overwrite was not requested.
        ValidationError: If a payload path is invalid or the checksum mismatches.
    """
    iso_path = Path(request.iso_path)
    if not iso_path.is_file():
        raise ValidationError(f"source ISO not found: {iso_path}")
    if request.reference and not os.access(iso_path, os.R_OK):
        raise ValidationError(f"source ISO is not readable: {iso_path}")
    _reject_unsafe_segment(request.category, "category")
    _reject_unsafe_segment(request.family, "family")
    _reject_unsafe_segment(request.slug, "slug")

    staged_dir = workspace.media_dir(request.target, request.category, request.family) / request.slug
    _assert_inside(workspace.root.resolve(), staged_dir)
    destination = staged_dir / iso_path.name
    payload_root = staged_dir / "payload"

    # The copy path checksums while copying and reference staging checksums its
    # own source, so only a dry run needs an eager value here.
    sha256 = ""
    if request.dry_run:
        sha256 = request.expected_sha256
    payload_rel = {role: Path("payload") / Path(path).name for role, path in request.payloads.items()}

    if request.dry_run:
        LOG.info(
            "dry run: would stage media",
            extra={"iso": str(iso_path), "destination": str(destination), "target": request.target, "reference": request.reference},
        )
        return StageResult(
            staged_dir=staged_dir,
            iso_destination=None if request.reference else destination,
            sha256=sha256,
            payload_paths={role: str(path) for role, path in payload_rel.items()},
            dry_run=True,
            bytes_written=0,
            iso_mode="reference" if request.reference else "copy",
            source_iso=str(iso_path) if request.reference else "",
        )

    if staged_dir.exists() and any(staged_dir.iterdir()) and not request.overwrite:
        raise DuplicateMediaError(f"media already staged at {staged_dir}; pass --overwrite to replace it")

    staged_dir.mkdir(parents=True, exist_ok=True)
    if request.reference:
        checksum = _sha256(iso_path, False)
        if request.expected_sha256 and checksum != request.expected_sha256.lower():
            raise ValidationError(f"checksum mismatch for {iso_path.name}: expected {request.expected_sha256}, got {checksum}")
        payload_root.mkdir(parents=True, exist_ok=True)
        staged_paths = _extract_payloads(iso_path, payload_root, request.payloads)
        if request.initrd_iso and "initrd" in staged_paths:
            _embed_iso_in_initrd(staged_dir / staged_paths["initrd"], iso_path, request.initrd_iso)
        LOG.info(
            "staged media by reference",
            extra={"iso": str(iso_path), "target": request.target, "sha256": checksum, "payloads": len(staged_paths)},
        )
        return StageResult(
            staged_dir=staged_dir,
            iso_destination=None,
            sha256=checksum,
            payload_paths={role: str(path) for role, path in staged_paths.items()},
            dry_run=False,
            bytes_written=0,
            iso_mode="reference",
            source_iso=str(iso_path),
        )

    partial = destination.with_suffix(destination.suffix + ".part")
    payload_root.mkdir(parents=True, exist_ok=True)
    try:
        checksum, written = _copy_with_checksum(iso_path, partial)
        if request.expected_sha256 and checksum != request.expected_sha256.lower():
            raise ValidationError(f"checksum mismatch for {iso_path.name}: expected {request.expected_sha256}, got {checksum}")
        if partial.exists():
            os.replace(partial, destination)
    except Exception:
        _cleanup_partial(partial)
        raise

    staged_paths = _extract_payloads(iso_path, payload_root, request.payloads)
    LOG.info("staged media", extra={"iso": iso_path.name, "target": request.target, "bytes": written, "sha256": checksum})
    return StageResult(
        staged_dir=staged_dir,
        iso_destination=destination,
        sha256=checksum,
        payload_paths={role: str(path) for role, path in staged_paths.items()},
        dry_run=False,
        bytes_written=written,
    )


NEWC_MAGIC = "070701"
NEWC_TRAILER = "TRAILER!!!"


def _embed_iso_in_initrd(initrd: Path, iso_path: Path, member: str) -> None:
    """Rewrite an initrd so it carries the whole source ISO at ``member``.

    Proxmox' initrd only searches block devices for its ISO; for a network boot
    it loop-mounts ``/proxmox.iso`` from the initrd instead. The kernel unpacks a
    single compressed archive, so the image is recompressed as one stream with
    the ISO as the first cpio member and the original archive behind it.

    Args:
        initrd: Extracted initrd payload, replaced in place.
        iso_path: Source image to embed.
        member: Path inside the initrd, for example ``/proxmox.iso``.

    Raises:
        ValidationError: If ``zstd`` is unavailable or the original initrd is
            not a zstd-compressed cpio archive.
    """
    if shutil.which("zstd") is None:
        raise ValidationError("zstd is required to embed the ISO in the initrd; install the zstd package")
    original = subprocess.run(["zstd", "-dc", str(initrd)], capture_output=True, check=False)
    if original.returncode != 0:
        raise ValidationError(f"{initrd.name} is not a zstd-compressed initrd: {original.stderr.decode(errors='replace').strip()}")
    name = member.strip("/")
    iso_size = iso_path.stat().st_size
    replacement = initrd.with_suffix(initrd.suffix + ".new")
    with replacement.open("wb") as handle:
        writer = subprocess.Popen(["zstd", "-1", "-q", "-c"], stdin=subprocess.PIPE, stdout=handle)
        stream = writer.stdin
        assert stream is not None  # stdin is a pipe we just created
        try:
            _write_newc_header(stream, name, iso_size)
            with iso_path.open("rb") as iso:
                while chunk := iso.read(CHUNK):
                    stream.write(chunk)
            _pad(stream, iso_size)
            _write_newc_header(stream, NEWC_TRAILER, 0)
            stream.write(original.stdout)
        except BaseException:
            writer.kill()
            writer.wait()
            replacement.unlink(missing_ok=True)
            raise
        stream.close()
        if writer.wait() != 0:
            replacement.unlink(missing_ok=True)
            raise ValidationError(f"zstd failed to recompress {initrd.name}")
    os.replace(replacement, initrd)
    LOG.info("embedded ISO in initrd", extra={"initrd": str(initrd), "member": name, "iso_bytes": iso_size})


def _write_newc_header(stream, name: str, size: int) -> None:  # noqa: ANN001
    """Write one newc cpio header and its name padding."""
    encoded = name.encode("ascii") + b"\0"
    fields = (0, 0o100644, 0, 0, 1, 0, size, 0, 0, 0, 0, len(encoded), 0)
    stream.write((NEWC_MAGIC + "".join(f"{value:08X}" for value in fields)).encode("ascii") + encoded)
    _pad(stream, 110 + len(encoded))


def _pad(stream, size: int) -> None:  # noqa: ANN001
    """Write the 4-byte alignment padding cpio expects after ``size`` bytes."""
    stream.write(b"\0" * (-size % 4))


def _extract_payloads(iso_path: Path, payload_root: Path, payloads: dict[str, str]) -> dict[str, Path]:
    """Extract the requested payload files from the image.

    Args:
        iso_path: Source image.
        payload_root: Directory that receives extracted files.
        payloads: Mapping of payload role to in-image path.

    Returns:
        Mapping of payload role to the staged relative path.

    Raises:
        ValidationError: If the image cannot be opened or a payload is absent.
    """
    if not payloads:
        return {}
    from pycdlib import PyCdlib

    from provisioning.media.inspect import inspect_iso

    wanted: dict[str, Path] = {}
    image = inspect_iso(iso_path)
    for role, in_image_path in payloads.items():
        source_name = image.files.get(in_image_path.lstrip("/").lower())
        if source_name is None:
            raise ValidationError(f"payload {role!r} not present in {iso_path.name}: {in_image_path}")
        wanted[role] = Path(source_name)

    iso = PyCdlib()
    iso.open(str(iso_path))
    extracted: dict[str, Path] = {}
    try:
        dialect_attr = _dialect(iso)
        for role, source_path in wanted.items():
            target = payload_root / source_path.name
            with target.open("wb") as handle:
                iso.get_file_from_iso_fp(handle, **{dialect_attr: "/" + str(source_path).lstrip("/")})
            extracted[role] = Path("payload") / source_path.name
    finally:
        iso.close()
    return extracted


def _dialect(iso) -> str:  # noqa: ANN001
    """Return the path dialect keyword matching the image's extensions."""
    if iso.has_rock_ridge():
        return "rr_path"
    if iso.has_joliet():
        return "joliet_path"
    return "iso_path"


def _copy_with_checksum(source: Path, destination: Path) -> tuple[str, int]:
    """Copy a file while computing its SHA-256 checksum."""
    digest = hashlib.sha256()
    written = 0
    with source.open("rb") as reader, destination.open("wb") as writer:
        while chunk := reader.read(CHUNK):
            digest.update(chunk)
            writer.write(chunk)
            written += len(chunk)
    return digest.hexdigest(), written


def _sha256(path: Path, dry_run: bool) -> str:
    """Return the checksum of a file, or an empty string for a dry run."""
    if dry_run:
        return ""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _cleanup_partial(path: Path) -> None:
    """Remove a partial copy if it exists."""
    if path.exists():
        path.unlink()


def _assert_inside(root: Path, candidate: Path) -> None:
    """Raise when ``candidate`` resolves outside ``root``."""
    resolved = candidate.resolve()
    if root not in resolved.parents and resolved != root:
        raise SafetyError(f"refusing to write outside the workspace: {candidate}")


def _reject_unsafe_segment(value: str, label: str) -> None:
    """Reject path segments that could escape the staging root."""
    if not value or value in {".", ".."} or "/" in value or "\\" in value:
        raise SafetyError(f"invalid {label}: {value!r}")


def prune(workspace: Workspace, target: str, category: str, family: str, slug: str) -> None:
    """Remove a staged media directory.

    Args:
        workspace: Workspace containing the media.
        target: ``usb`` or ``pxe``.
        category: Menu category.
        family: OS family.
        slug: Media directory name.
    """
    directory = workspace.media_dir(target, category, family) / slug
    _reject_unsafe_segment(slug, "slug")
    _reject_unsafe_segment(category, "category")
    _reject_unsafe_segment(family, "family")
    _assert_inside(workspace.root.resolve(), directory)
    if directory.exists():
        shutil.rmtree(directory)
        LOG.info("removed staged media", extra={"directory": str(directory), "target": target})
