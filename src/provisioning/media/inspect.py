"""ISO9660 inspection.

Reading is delegated to :mod:`pycdlib`, a pure Python ISO9660 implementation, so
inspection does not depend on host binaries and works identically in CI. The
inspector exposes only what the control plane needs: the volume identifier, the
file tree, small metadata files and El Torito firmware entries.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from provisioning.errors import InspectionError

MAX_METADATA_BYTES = 64 * 1024
ISO_SECTOR = 2048


@dataclass(frozen=True)
class ElToritoEntry:
    """One El Torito boot catalogue entry.

    Attributes:
        platform: Platform identifier, ``bios`` or ``efi``.
        media_name: Section identifier stored in the catalogue, when present.
        load_rba: Load address in ISO sectors.
        sector_count: Size of the boot image in sectors.
    """

    platform: str
    media_name: str
    load_rba: int
    sector_count: int


@dataclass(frozen=True)
class IsoImage:
    """Immutable view over an opened ISO9660 image.

    Attributes:
        path: Source image path.
        volume_id: ISO9660 volume identifier, stripped.
        files: Mapping of normalised (lowercase, no leading slash) path to original path.
        directories: Normalised directory paths present in the image.
        eltorito: El Torito boot entries detected in the image.
        size: Image size in bytes.
    """

    path: Path
    volume_id: str
    files: dict[str, str]
    directories: tuple[str, ...]
    eltorito: tuple[ElToritoEntry, ...]
    size: int
    _reader: Any = field(default=None, repr=False, compare=False)

    def has(self, path: str) -> bool:
        """Return whether an exact normalised file path exists."""
        return _normalise(path) in self.files

    def has_prefix(self, prefix: str) -> bool:
        """Return whether any file lives under a normalised directory prefix."""
        wanted = _normalise(prefix).rstrip("/") + "/"
        return any(name.startswith(wanted) for name in self.files)

    def find(self, pattern: str) -> list[str]:
        """Return normalised paths matching a glob pattern."""
        return sorted(p for p in self.files if Path(p).match(pattern))

    def first(self, *candidates: str) -> str | None:
        """Return the first candidate path that exists in the image."""
        for candidate in candidates:
            if self.has(candidate):
                return self.files[_normalise(candidate)]
        return None

    def read_text(self, path: str, limit: int = MAX_METADATA_BYTES) -> str | None:
        """Read a small text file from the image.

        Args:
            path: Path inside the image.
            limit: Maximum number of bytes to read.

        Returns:
            Decoded content, or ``None`` when the file is absent or unreadable.
        """
        key = _normalise(path)
        original = self.files.get(key)
        if original is None:
            return None
        try:
            from pycdlib import PyCdlib
        except ImportError:  # pragma: no cover - dependency is declared
            return None
        iso = PyCdlib()
        try:
            iso.open(str(self.path))
            if iso.has_rock_ridge():
                dialect = "rr_path"
            elif iso.has_joliet():
                dialect = "joliet_path"
            else:
                dialect = "iso_path"
            buffer = io.BytesIO()
            iso.get_file_from_iso_fp(buffer, **{dialect: "/" + original.lstrip("/")})
            return buffer.getvalue()[:limit].decode("utf-8", errors="replace")
        except Exception:  # pragma: no cover - defensive, pycdlib error surface
            return None
        finally:
            try:
                iso.close()
            except Exception:  # pragma: no cover - defensive
                pass

    def sha256(self, chunk_size: int = 1 << 20) -> str:
        """Compute the SHA-256 checksum of the source image."""
        digest = hashlib.sha256()
        with self.path.open("rb") as handle:
            while chunk := handle.read(chunk_size):
                digest.update(chunk)
        return digest.hexdigest()


class _IsoReader:
    """Thin wrapper that hides pycdlib path dialects behind one interface."""

    def __init__(self, iso: Any) -> None:
        self._iso = iso
        if iso.has_rock_ridge():
            self._dialect = "rr_path"
        elif iso.has_joliet():
            self._dialect = "joliet_path"
        else:
            self._dialect = "iso_path"

    def walk(self) -> tuple[dict[str, str], tuple[str, ...]]:
        """Return normalised files and directories of the whole image."""
        files: dict[str, str] = {}
        directories: set[str] = set()
        kwargs = {self._dialect: "/"}
        for dirname, dirlist, filelist in self._iso.walk(**kwargs):
            for name in dirlist:
                directories.add(_normalise(f"{dirname}/{name}"))
            for name in filelist:
                full = f"{dirname}/{name}"
                files[_normalise(full)] = full
        return files, tuple(sorted(directories))

    def read_file(self, buffer: io.BytesIO, path: str, limit: int) -> None:
        """Read up to ``limit`` bytes of a file into ``buffer``."""
        kwargs = {self._dialect: path}
        self._iso.get_file_from_iso_fp(buffer, **kwargs)
        if buffer.tell() > limit:  # pragma: no cover - defensive
            data = buffer.getvalue()[:limit]
            buffer.seek(0)
            buffer.truncate()
            buffer.write(data)


def inspect_iso(path: str | Path) -> IsoImage:
    """Open and inspect an ISO9660 image.

    Args:
        path: Path to the image file.

    Returns:
        The populated :class:`IsoImage`.

    Raises:
        InspectionError: If the path is missing, not a file, not ISO9660, or unreadable.
    """
    source = Path(path)
    if not source.exists():
        raise InspectionError(f"ISO image not found: {source}")
    if not source.is_file():
        raise InspectionError(f"not a regular file: {source}")
    if source.stat().st_size < 17 * ISO_SECTOR:
        raise InspectionError(f"file is too small to be an ISO9660 image: {source}")

    try:
        from pycdlib import PyCdlib
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise InspectionError("pycdlib is required for ISO inspection") from exc

    iso = PyCdlib()
    try:
        iso.open(str(source))
        volume_id = iso.pvd.volume_identifier.decode("ascii", errors="replace").strip()
        reader = _IsoReader(iso)
        files, directories = reader.walk()
        eltorito = _eltorito_entries(iso)
    except InspectionError:
        raise
    except Exception as exc:
        raise InspectionError(f"cannot read ISO9660 image {source}: {exc}") from exc
    finally:
        try:
            iso.close()
        except Exception:  # pragma: no cover - defensive
            pass

    return IsoImage(
        path=source,
        volume_id=volume_id,
        files=files,
        directories=directories,
        eltorito=eltorito,
        size=source.stat().st_size,
        _reader=reader,
    )


def _eltorito_entries(iso: Any) -> tuple[ElToritoEntry, ...]:
    """Extract El Torito boot entries from an opened image.

    pycdlib exposes a validation entry plus section headers; the section platform
    id (0x00 BIOS, 0xEF UEFI) is the reliable firmware indicator, so it is used
    instead of guessing from image names.
    """
    catalog = getattr(iso, "eltorito_boot_catalog", None)
    if catalog is None:
        return ()
    entries: list[ElToritoEntry] = []
    for section in getattr(catalog, "sections", []):
        platform_id = int(getattr(section, "platform_id", 0) or 0)
        platform = "efi" if platform_id == 0xEF else "bios"
        raw_id = getattr(section, "id_string", b"") or b""
        media_name = _decode_identifier(raw_id)
        for entry in getattr(section, "section_entries", []):
            entries.append(
                ElToritoEntry(
                    platform=platform,
                    media_name=media_name,
                    load_rba=int(getattr(entry, "load_rba", 0) or 0),
                    sector_count=int(getattr(entry, "sector_count", 0) or 0),
                )
            )
    if not entries:
        initial = getattr(catalog, "initial_entry", None)
        if initial is not None:
            entries.append(
                ElToritoEntry(
                    platform="bios",
                    media_name="",
                    load_rba=int(getattr(initial, "load_rba", 0) or 0),
                    sector_count=int(getattr(initial, "sector_count", 0) or 0),
                )
            )
    return tuple(entries)


def _decode_identifier(value: object) -> str:
    """Decode a catalogue identifier to a stripped string."""
    if isinstance(value, bytes):
        return value.decode("ascii", errors="replace").strip("\x00 ")
    return str(value).strip()


def _normalise(path: str) -> str:
    """Normalise an in-image path to lowercase without a leading slash."""
    return path.replace("\\", "/").lstrip("/").rstrip("/").lower()
