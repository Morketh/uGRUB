"""Profile loading from the declarative registry.

Profiles are declared in ``config/profiles.toml``. The control plane never
discovers profiles by scanning arbitrary preseed files: menus and unattended
entries are generated from the registry only.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from provisioning.errors import ValidationError


@dataclass(frozen=True)
class Profile:
    """A provisioning profile.

    Attributes:
        id: Stable profile identifier used in menus and manifests.
        family: OS family the profile targets.
        label: Human readable label shown in menus.
        description: Longer description shown by ``list-profiles``.
        preseed_files: Preseed fragments in composition order.
        package_files: Package list fragments in merge order.
    """

    id: str
    family: str
    label: str
    description: str
    preseed_files: tuple[Path, ...] = field(default_factory=tuple)
    package_files: tuple[Path, ...] = field(default_factory=tuple)

    def validate(self) -> list[str]:
        """Return problems with this profile definition."""
        problems: list[str] = []
        if not self.id:
            problems.append("profile has no id")
        if not self.family:
            problems.append(f"{self.id}: profile has no family")
        if not self.preseed_files:
            problems.append(f"{self.id}: profile has no preseed fragments")
        for path in (*self.preseed_files, *self.package_files):
            if not path.is_file():
                problems.append(f"{self.id}: missing fragment {path}")
        return problems


class ProfileRegistry:
    """Loaded set of profiles.

    Attributes:
        profiles: Mapping of profile id to profile.
        source: Registry file the profiles were loaded from.
    """

    def __init__(self, profiles: dict[str, Profile], source: Path) -> None:
        """Store the loaded profiles and their source file."""
        self.profiles = profiles
        self.source = source

    @classmethod
    def load(cls, repository: Path) -> ProfileRegistry:
        """Load profiles from ``config/profiles.toml``.

        Args:
            repository: Repository root.

        Returns:
            The registry.

        Raises:
            ValidationError: If the registry is missing, malformed, has duplicate
                ids, or references files outside the repository.
        """
        registry_path = repository / "config" / "profiles.toml"
        if not registry_path.is_file():
            raise ValidationError(f"profile registry not found: {registry_path}")
        try:
            data = tomllib.loads(registry_path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ValidationError(f"invalid profile registry: {exc}") from exc

        profiles: dict[str, Profile] = {}
        root = repository.resolve()
        for item in data.get("profile", []):
            profile_id = str(item.get("id", "")).strip()
            if not profile_id:
                raise ValidationError("profile entry without an id")
            if profile_id in profiles:
                raise ValidationError(f"duplicate profile id: {profile_id}")
            preseed = tuple(_resolve(root, path, profile_id) for path in item.get("preseed", []))
            packages = tuple(_resolve(root, path, profile_id) for path in item.get("packages", []))
            profiles[profile_id] = Profile(
                id=profile_id,
                family=str(item.get("family", "")),
                label=str(item.get("label", profile_id)),
                description=str(item.get("description", "")),
                preseed_files=preseed,
                package_files=packages,
            )
        if not profiles:
            raise ValidationError(f"profile registry is empty: {registry_path}")
        return cls(profiles=profiles, source=registry_path)

    def get(self, profile_id: str) -> Profile:
        """Return a profile by id.

        Raises:
            ValidationError: If the id is unknown.
        """
        try:
            return self.profiles[profile_id]
        except KeyError as exc:
            known = ", ".join(sorted(self.profiles)) or "none"
            raise ValidationError(f"unknown profile {profile_id!r}; known: {known}") from exc

    def for_family(self, family: str) -> list[Profile]:
        """Return profiles targeting a family, sorted by id."""
        return [profile for _, profile in sorted(self.profiles.items()) if profile.family == family]

    def ids(self) -> list[str]:
        """Return all profile ids sorted."""
        return sorted(self.profiles)


def _resolve(root: Path, relative: str, profile_id: str) -> Path:
    """Resolve a registry path and reject paths that escape the repository."""
    candidate = (root / relative).resolve()
    if root not in candidate.parents and candidate != root:
        raise ValidationError(f"{profile_id}: fragment escapes the repository: {relative}")
    return candidate
