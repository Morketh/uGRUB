"""Validation helpers for package manifests."""

from __future__ import annotations

from pathlib import Path

from provisioning.packages.manifest import PackageManifest, load_package_files


def validate_package_files(paths: tuple[Path, ...] | list[Path], available: Path | None = None) -> list[str]:
    """Validate package list files and optionally report packages missing from a repository index.

    Args:
        paths: Package list files.
        available: Optional newline separated list of package names known to the repository.

    Returns:
        Validation problems; an empty list means the manifests are usable.
    """
    try:
        manifest = load_package_files(paths)
    except Exception as exc:  # noqa: BLE001 - surfaced as a validation problem
        return [str(exc)]

    problems = manifest.problems()
    if available is not None and available.is_file():
        known = {line.strip() for line in available.read_text(encoding="utf-8").splitlines() if line.strip()}
        missing = [name for name in manifest.packages if name not in known]
        if missing:
            problems.append(f"packages not present in repository index: {', '.join(missing)}")
    return problems


def manifest_summary(manifest: PackageManifest) -> str:
    """Return a one line summary of a package manifest."""
    duplicates = f", {len(manifest.duplicates)} duplicate(s) collapsed" if manifest.duplicates else ""
    return f"{len(manifest.packages)} package(s) from {len(manifest.sources)} file(s){duplicates}"
