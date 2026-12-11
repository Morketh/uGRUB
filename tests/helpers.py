"""Helpers that build staged media through the production code path."""

from __future__ import annotations

from pathlib import Path

from provisioning.api.media import deployment_path, media_identifier, payload_map
from provisioning.media.detect import ClassificationRules, classify
from provisioning.media.inspect import inspect_iso
from provisioning.media.manifest import BootCapabilities, MediaRecord, TargetState
from provisioning.media.stage import StageRequest, stage_media
from provisioning.packages.manifest import load_package_files
from provisioning.preseed.compose import PreseedDocument, compose_preseed
from provisioning.profiles.load import ProfileRegistry
from provisioning.workspace import Workspace


def preseed_documents(registry: ProfileRegistry) -> dict[str, PreseedDocument]:
    """Compose every registered profile, as the CLI does before planning."""
    documents: dict[str, PreseedDocument] = {}
    for profile_id in registry.ids():
        profile = registry.get(profile_id)
        documents[profile_id] = compose_preseed(profile, packages=load_package_files(profile.package_files))
    return documents


def ingest(
    workspace: Workspace,
    iso: Path,
    rules: ClassificationRules,
    registry: ProfileRegistry,
    targets: tuple[str, ...] = ("usb",),
    *,
    with_live_root: bool = False,
) -> MediaRecord:
    """Stage a fixture ISO exactly the way ``add-media`` does.

    Args:
        workspace: Destination workspace.
        iso: Source image.
        rules: Classification rules.
        registry: Profile registry.
        targets: Deployment targets to stage.
        with_live_root: Whether to extract the live root filesystem payload.

    Returns:
        The staged media record.
    """
    image = inspect_iso(iso)
    metadata = classify(image, rules)
    payloads = payload_map(image, metadata.handler, metadata.family, with_live_root)
    media_id = media_identifier(metadata)
    profiles = [profile.id for profile in registry.for_family(metadata.family)]
    name_parts = [metadata.label, metadata.version]
    if metadata.edition:
        name_parts.append(metadata.edition.title())
    record = MediaRecord(
        media_id=media_id,
        name=" ".join(part for part in name_parts if part),
        category=metadata.category,
        family=metadata.family,
        distro=metadata.distro,
        version=metadata.version,
        arch=metadata.arch,
        edition=metadata.edition,
        handler=metadata.handler,
        iso_filename=image.path.name,
        iso_size=image.size,
        capabilities=BootCapabilities(
            bios=metadata.bios,
            uefi=metadata.uefi,
            usb=metadata.usb,
            pxe=metadata.pxe,
            normal=metadata.usb or metadata.pxe,
            unattended=bool(profiles) and metadata.family == "debian" and metadata.pxe,
        ),
        profiles=profiles,
        payload_sources=dict(payloads),
        notes=list(metadata.notes),
        auto_install=metadata.auto_install,
    )
    for target in targets:
        result = stage_media(
            workspace,
            StageRequest(
                iso_path=image.path,
                target=target,
                category=metadata.category,
                family=metadata.family,
                slug=media_id,
                payloads=payloads,
                overwrite=True,
            ),
        )
        record.sha256 = result.sha256
        record.targets[target] = TargetState(
            staged=True,
            path=deployment_path(target, metadata.category, metadata.family, media_id),
            payloads={role: str(path) for role, path in result.payload_paths.items()},
        )
    return record
