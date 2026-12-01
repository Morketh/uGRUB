"""Filesystem layout shared by both deployment backends.

The workspace is the single place where staged media, manifests and generated
GRUB output live. The same class points at a development checkout (``state/``)
or at the networked NFS content store, which keeps the control plane free of
target specific paths.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

TARGETS = ("usb", "pxe")
FIRMWARES = ("bios", "uefi")


@dataclass(frozen=True)
class Workspace:
    """Rooted view over the provisioning content store.

    Attributes:
        root: Directory that holds ``media/``, ``manifests/`` and ``generated/``.
    """

    root: Path

    @classmethod
    def default(cls, repository: Path) -> Workspace:
        """Return the default development workspace for a repository checkout."""
        return cls(root=repository / "state")

    @property
    def media_root(self) -> Path:
        """Directory holding staged source ISO images per target."""
        return self.root / "media"

    @property
    def manifests_dir(self) -> Path:
        """Directory holding JSON manifests."""
        return self.root / "manifests"

    @property
    def manifest_path(self) -> Path:
        """Path of the media manifest consumed by menu generation."""
        return self.manifests_dir / "media.json"

    @property
    def generated_dir(self) -> Path:
        """Directory holding generated GRUB configurations per target and firmware."""
        return self.root / "generated"

    def media_dir(self, target: str, category: str, family: str) -> Path:
        """Return the staging directory for one media item.

        Args:
            target: ``usb`` or ``pxe``.
            category: Menu category such as ``production``.
            family: OS family such as ``debian``.

        Returns:
            Path beneath ``media/<target>/<category>/<family>``.
        """
        _require_target(target)
        return self.media_root / target / category / family

    def payload_dir(self, target: str, category: str, family: str, slug: str) -> Path:
        """Return the extracted boot payload directory for one media item."""
        return self.media_dir(target, category, family) / slug / "payload"

    def generated_path(self, target: str, firmware: str) -> Path:
        """Return the generated GRUB config path for a target and firmware."""
        _require_target(target)
        _require_firmware(firmware)
        return self.generated_dir / target / firmware / "grub.cfg"

    def ensure(self) -> None:
        """Create the workspace skeleton, including both targets and firmwares."""
        self.manifests_dir.mkdir(parents=True, exist_ok=True)
        for target in TARGETS:
            (self.media_root / target).mkdir(parents=True, exist_ok=True)
            for firmware in FIRMWARES:
                (self.generated_dir / target / firmware).mkdir(parents=True, exist_ok=True)


def _require_target(target: str) -> None:
    if target not in TARGETS:
        raise ValueError(f"unknown deployment target: {target!r}")


def _require_firmware(firmware: str) -> None:
    if firmware not in FIRMWARES:
        raise ValueError(f"unknown firmware: {firmware!r}")
