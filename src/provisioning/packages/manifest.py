"""Package manifests rendered into Debian installer ``pkgsel/include``."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from provisioning.errors import ValidationError

# Debian policy: package names start with an alphanumeric, then lowercase
# alphanumerics plus '+', '-' and '.'. Version constraints are allowed by the
# installer but rejected here so manifests stay distribution-agnostic.
PACKAGE_NAME = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")
PKGSEL_PLACEHOLDER = "injected-by-package-manifest"


@dataclass
class PackageManifest:
    """Ordered, de-duplicated package selection.

    Attributes:
        packages: Package names in first-seen order.
        duplicates: Names that appeared more than once across the input files.
        sources: Files that contributed packages.
    """

    packages: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    sources: list[Path] = field(default_factory=list)

    def add(self, name: str, source: Path) -> None:
        """Add a package name, recording duplicates instead of repeating it."""
        if name in self.packages:
            if name not in self.duplicates:
                self.duplicates.append(name)
            return
        self.packages.append(name)
        if source not in self.sources:
            self.sources.append(source)

    def render_pkgsel(self) -> str:
        """Return the ``pkgsel/include`` value for this selection."""
        return " ".join(self.packages)

    def problems(self) -> list[str]:
        """Return validation problems for the current selection."""
        problems: list[str] = []
        for name in self.packages:
            if not PACKAGE_NAME.match(name):
                problems.append(f"invalid package name: {name!r}")
        return problems


def parse_package_lines(text: str) -> list[str]:
    """Parse package lines, ignoring blanks and ``#`` comments.

    Args:
        text: Raw file content.

    Returns:
        Package names in file order.
    """
    names: list[str] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        for token in line.split():
            names.append(token)
    return names


def load_package_files(paths: tuple[Path, ...] | list[Path]) -> PackageManifest:
    """Load and merge package list files.

    Args:
        paths: Package list files in merge order.

    Returns:
        The merged manifest.

    Raises:
        ValidationError: If a file is missing or contains invalid package names.
    """
    manifest = PackageManifest()
    for path in paths:
        file_path = Path(path)
        if not file_path.is_file():
            raise ValidationError(f"package list not found: {file_path}")
        names = parse_package_lines(file_path.read_text(encoding="utf-8"))
        for name in names:
            if not PACKAGE_NAME.match(name):
                raise ValidationError(f"{file_path.name}: invalid package name {name!r}")
            manifest.add(name, file_path)
    problems = manifest.problems()
    if problems:
        raise ValidationError("invalid package manifest", problems)
    return manifest
