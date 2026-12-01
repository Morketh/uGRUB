"""Validation of the profile registry."""

from __future__ import annotations

from pathlib import Path

from provisioning.errors import ValidationError
from provisioning.packages.manifest import load_package_files
from provisioning.preseed.compose import compose_preseed
from provisioning.preseed.validate import validate_preseed
from provisioning.profiles.load import ProfileRegistry


def validate_registry(registry: ProfileRegistry, families: set[str] | None = None) -> list[str]:
    """Validate every profile in a registry.

    Args:
        registry: Loaded registry.
        families: Known family ids; profiles outside this set are reported.

    Returns:
        Problems found; an empty list means every profile is usable.
    """
    problems: list[str] = []
    for profile_id in registry.ids():
        profile = registry.get(profile_id)
        problems.extend(profile.validate())
        if families is not None and profile.family not in families:
            problems.append(f"{profile_id}: unknown family {profile.family!r}")
        try:
            packages = load_package_files(profile.package_files)
            document = compose_preseed(profile, packages=packages)
        except (ValidationError, OSError) as exc:
            problems.append(f"{profile_id}: {exc}")
            continue
        problems.extend(f"{profile_id}: {problem}" for problem in validate_preseed(document))
        if not packages.packages and not document.get("pkgsel/include"):
            problems.append(f"{profile_id}: profile selects no packages")
    return problems


def resolve_fragment(repository: Path, relative: str) -> Path:
    """Resolve a fragment path and reject escapes outside the repository."""
    root = repository.resolve()
    candidate = (root / relative).resolve()
    if root not in candidate.parents and candidate != root:
        raise ValidationError(f"fragment escapes the repository: {relative}")
    return candidate
