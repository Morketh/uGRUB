"""Deployment plan primitives shared by both backends.

A plan is data: the artifacts to write and the host commands a human must run.
Nothing in this module executes privileged operations. Formatting, partitioning
and service activation are always explicit, separate actions.
"""

from __future__ import annotations

import shutil
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

from provisioning.errors import SafetyError, ValidationError
from provisioning.log import get_logger

LOG = get_logger("deployment")


@dataclass
class Artifact:
    """One file to write.

    Attributes:
        relative_path: Destination path relative to the deployment root.
        content: Text content, or ``None`` when copying ``source``.
        source: Source file to copy when ``content`` is ``None``.
        mode: File mode applied after writing.
        description: Human readable description used in reports.
    """

    relative_path: str
    content: str | None = None
    source: Path | None = None
    mode: int = 0o644
    description: str = ""

    def validate(self) -> list[str]:
        """Return problems with this artifact definition."""
        problems: list[str] = []
        if self.content is None and self.source is None:
            problems.append(f"{self.relative_path}: artifact has neither content nor source")
        if self.content is not None and self.source is not None:
            problems.append(f"{self.relative_path}: artifact has both content and source")
        if Path(self.relative_path).is_absolute():
            problems.append(f"{self.relative_path}: destination must be relative")
        if ".." in Path(self.relative_path).parts:
            problems.append(f"{self.relative_path}: destination escapes the deployment root")
        if self.source is not None and not Path(self.source).exists():
            problems.append(f"{self.relative_path}: source missing: {self.source}")
        return problems


@dataclass
class DeploymentPlan:
    """A complete, non-executing deployment description.

    Attributes:
        target: ``usb`` or ``pxe``.
        artifacts: Files to write.
        host_actions: Privileged commands a human must run, in order.
        warnings: Non-fatal observations.
        problems: Fatal validation problems.
    """

    target: str
    artifacts: list[Artifact] = field(default_factory=list)
    host_actions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def validate(self) -> list[str]:
        """Return every problem with this plan."""
        problems = list(self.problems)
        destinations: set[str] = set()
        for artifact in self.artifacts:
            problems.extend(artifact.validate())
            if artifact.relative_path in destinations:
                problems.append(f"duplicate destination: {artifact.relative_path}")
            destinations.add(artifact.relative_path)
        if self.target not in {"usb", "pxe"}:
            problems.append(f"unknown target: {self.target}")
        return problems


class DeploymentTarget(ABC):
    """Base class for deployment backends."""

    target: str

    @abstractmethod
    def plan(self, *args: object, **options: object) -> DeploymentPlan:
        """Return a deployment plan for this target."""

    def apply(self, plan: DeploymentPlan, root: Path, *, dry_run: bool = False) -> list[Path]:
        """Write a plan beneath ``root``.

        Args:
            plan: Validated plan.
            root: Deployment root, for example a mounted USB drive.
            dry_run: Report destinations without writing.

        Returns:
            Paths written, or would-be written paths for a dry run.

        Raises:
            ValidationError: If the plan is invalid.
            SafetyError: If a destination escapes ``root``.
        """
        problems = plan.validate()
        if problems:
            raise ValidationError("deployment plan is invalid", problems)

        root = Path(root)
        written: list[Path] = []
        for artifact in plan.artifacts:
            destination = root / artifact.relative_path
            resolved = destination.resolve()
            if root.resolve() not in resolved.parents and resolved != root.resolve():
                raise SafetyError(f"destination escapes the deployment root: {destination}")
            if dry_run:
                written.append(destination)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            if artifact.content is not None:
                destination.write_text(artifact.content, encoding="utf-8")
            elif artifact.source is not None:
                shutil.copy2(artifact.source, destination)
            destination.chmod(artifact.mode)
            written.append(destination)
        LOG.info("applied deployment plan", extra={"target": plan.target, "root": str(root), "files": len(written), "dry_run": dry_run})
        return written
