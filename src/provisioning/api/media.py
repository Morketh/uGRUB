"""Media service: classification, staging and manifest management."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from provisioning.api.application import ProvisioningApplication
from provisioning.api.models import STATUS_NOT_STAGED, MediaView, TargetStatus
from provisioning.errors import DuplicateMediaError, ValidationError
from provisioning.media.detect import HANDLERS, MediaMetadata
from provisioning.media.inspect import IsoImage, inspect_iso
from provisioning.media.manifest import BootCapabilities, MediaRecord, TargetState
from provisioning.media.stage import StageRequest, prune, stage_media
from provisioning.workspace import Workspace

TARGETS = ("usb", "pxe")
# Handlers whose kernel and initrd live outside the El Torito image.
DEPLOYABLE_HANDLERS = frozenset({"debian_installer", "debian_live", "casper_live", "rhel_installer", "freebsd_installer", "proxmox_installer"})


@dataclass(frozen=True)
class InspectionResult:
    """Result of inspecting a single image without staging it.

    Attributes:
        iso_path: Source image.
        metadata: Detection result.
        payloads: Mapping of payload role to in-image path.
        volume_id: ISO9660 volume identifier.
        size_bytes: Image size.
        eltorito: Detected El Torito platforms.
        deployable: Whether a boot adapter exists for the layout.
    """

    iso_path: Path
    metadata: MediaMetadata
    payloads: dict[str, str]
    volume_id: str
    size_bytes: int
    eltorito: tuple[str, ...]
    deployable: bool


@dataclass(frozen=True)
class AddMediaResult:
    """Result of staging media.

    Attributes:
        media_id: Stable identifier assigned to the record.
        targets: Targets that were staged.
        staged_paths: Staged directory per target.
        sha256: Checksum of the staged image.
        dry_run: Whether anything was written.
    """

    media_id: str
    targets: tuple[str, ...]
    staged_paths: dict[str, str]
    sha256: str
    dry_run: bool


def payload_map(image: IsoImage, handler: str, family: str, with_live_root: bool) -> dict[str, str]:
    """Return the payload paths a handler needs from an image.

    Args:
        image: Inspected image.
        handler: Layout adapter name.
        family: OS family.
        with_live_root: Whether to include the live squashfs payload.

    Returns:
        Mapping of payload role to in-image path.
    """
    del family
    spec = HANDLERS.get(handler, {})
    payloads: dict[str, str] = {}
    kernel_glob = str(spec.get("kernel_glob", ""))
    initrd_glob = str(spec.get("initrd_glob", ""))
    kernels = image.find(kernel_glob) if kernel_glob else []
    initrds = image.find(initrd_glob) if initrd_glob else []
    if kernels:
        payloads["kernel"] = kernels[0]
    if initrds:
        payloads["initrd"] = initrds[0]
    if with_live_root:
        squashfs = image.find("*filesystem.squashfs")
        if squashfs:
            payloads["squashfs"] = squashfs[0]
    return payloads


def media_identifier(metadata: MediaMetadata) -> str:
    """Return a stable identifier for a classification result.

    The identifier is ``distro-version-edition-arch``; the edition segment is
    present only when classification matched an edition rule, so media without a
    product variant keeps the legacy ``distro-version-arch`` form.
    """
    parts = [str(metadata.distro), str(metadata.version)]
    edition = str(getattr(metadata, "edition", "") or "")
    if edition:
        parts.append(edition)
    parts.append(str(metadata.arch))
    return "-".join(parts).replace("/", "-").lower()


def deployment_path(target: str, category: str, family: str, media_id: str) -> str:
    """Return the deployment relative path recorded in a manifest."""
    if target == "usb":
        return f"images/{category}/{family}/{media_id}"
    return f"media/pxe/{category}/{family}/{media_id}"


class MediaService:
    """Media operations shared by every interface."""

    def __init__(self, application: ProvisioningApplication) -> None:
        """Bind the service to an application.

        Args:
            application: Shared application service.
        """
        self.app = application

    @property
    def workspace(self) -> Workspace:
        """Return the content store workspace."""
        return self.app.workspace

    def views(self, target: str | None = None) -> list[MediaView]:
        """Return media records as views.

        Args:
            target: Optional filter; only records staged for that target.

        Returns:
            Media views sorted by category, family and name.
        """
        records = list(self.app.manifest.records.values())
        if target:
            records = [record for record in records if record.targets.get(target, TargetState()).staged]
        views = [self._view(record) for record in records]
        views.sort(key=lambda view: (view.category, view.family, view.name, view.media_id))
        return views

    def get(self, media_id: str) -> MediaView:
        """Return one media view.

        Raises:
            ValidationError: If the media id is unknown.
        """
        record = self.app.manifest.records.get(media_id)
        if record is None:
            raise ValidationError(f"unknown media id: {media_id}")
        return self._view(record)

    def inspect(
        self,
        iso_path: Path,
        *,
        distro: str | None = None,
        family: str | None = None,
        category: str | None = None,
        with_live_root: bool = False,
    ) -> InspectionResult:
        """Inspect an image without staging it."""
        from provisioning.media.detect import classify

        image = inspect_iso(iso_path)
        metadata = classify(image, self.app.rules, distro=distro, family=family, category=category)
        payloads = payload_map(image, metadata.handler, metadata.family, with_live_root)
        return InspectionResult(
            iso_path=Path(iso_path),
            metadata=metadata,
            payloads=payloads,
            volume_id=image.volume_id,
            size_bytes=image.size,
            eltorito=tuple(entry.platform for entry in image.eltorito),
            deployable=metadata.handler in DEPLOYABLE_HANDLERS,
        )

    def payload_preview(self, iso_path: Path, *, with_live_root: bool = False) -> dict[str, str]:
        """Return the payload map for an image, using cached classification rules."""
        return payload_map(inspect_iso(iso_path), self._handler_for(iso_path), "", with_live_root)

    def add(
        self,
        iso_path: Path,
        targets: tuple[str, ...],
        *,
        name: str | None = None,
        distro: str | None = None,
        family: str | None = None,
        category: str | None = None,
        with_live_root: bool = False,
        dry_run: bool = False,
        overwrite: bool = False,
    ) -> AddMediaResult:
        """Inspect, classify and stage media for the requested targets.

        Args:
            iso_path: Source image.
            targets: Targets to stage.
            name: Display name override.
            distro: Distribution override.
            family: Family override.
            category: Category override.
            with_live_root: Extract the live root filesystem payload.
            dry_run: Plan without writing.
            overwrite: Replace an already staged copy.

        Returns:
            The staging result.

        Raises:
            ValidationError: If the media cannot be deployed as requested.
            DuplicateMediaError: If media is staged and overwrite was not requested.
        """
        for target in targets:
            if target not in TARGETS:
                raise ValidationError(f"unknown deployment target: {target}")

        inspection = self.inspect(iso_path, distro=distro, family=family, category=category, with_live_root=with_live_root)
        metadata = inspection.metadata
        if not inspection.deployable:
            raise ValidationError(f"{Path(iso_path).name}: handler {metadata.handler!r} has no implemented boot adapter (deferred); media cannot be deployed")
        if "pxe" in targets and not metadata.pxe:
            raise ValidationError(
                f"{Path(iso_path).name}: media is not network boot capable (handler {metadata.handler!r}); "
                "add it to USB only, or supply a dedicated network boot adapter"
            )
        if "usb" in targets and not metadata.usb:
            raise ValidationError(f"{Path(iso_path).name}: media has no removable-media boot payload")
        needs_live_root = "pxe" in targets and metadata.handler in {"debian_live", "casper_live"} and "squashfs" not in inspection.payloads
        if needs_live_root and not self._iso_is_served(Path(iso_path).resolve()):
            raise ValidationError(
                f"{Path(iso_path).name}: live media needs its root filesystem over the network; "
                "extract it with --with-live-root (API: with_live_root), or publish the ISO repository "
                "with [sources] mount and http_prefix in config/pxe.toml"
            )

        media_id = media_identifier(metadata)
        reused_id = self._registered_identifier(Path(iso_path), metadata, inspection.size_bytes)
        if media_id not in self.app.manifest.records and reused_id:
            media_id = reused_id
        existing = self.app.manifest.records.get(media_id)
        if existing is not None and not overwrite:
            raise DuplicateMediaError(f"media {media_id} is already registered; pass overwrite to replace it")

        profiles = tuple(profile.id for profile in self.app.registry.for_family(metadata.family))
        name_parts = [metadata.label, metadata.version]
        if metadata.edition:
            name_parts.append(metadata.edition.title())
        notes = list(metadata.notes)
        if reused_id and media_id == reused_id:
            notes.append(f"reused registered id {reused_id} for {Path(iso_path).name}")
        record = MediaRecord(
            media_id=media_id,
            name=name or " ".join(part for part in name_parts if part),
            category=metadata.category,
            family=metadata.family,
            distro=metadata.distro,
            version=metadata.version,
            arch=metadata.arch,
            edition=metadata.edition,
            handler=metadata.handler,
            iso_filename=Path(iso_path).name,
            iso_size=inspection.size_bytes,
            sha256="",
            capabilities=BootCapabilities(
                bios=metadata.bios,
                uefi=metadata.uefi,
                usb=metadata.usb,
                pxe=metadata.pxe,
                normal=metadata.usb or metadata.pxe,
                unattended=bool(profiles) and metadata.family == "debian" and metadata.pxe and metadata.handler == "debian_installer",
            ),
            profiles=list(profiles),
            targets={},
            notes=notes,
            payload_sources=dict(inspection.payloads),
            auto_install=metadata.auto_install,
        )

        staged_paths: dict[str, str] = {}
        source_path = Path(iso_path).resolve()
        for target in targets:
            # PXE keeps the ISO where it lives and stores only the payloads;
            # USB needs the complete image on the removable media.
            reference = target == "pxe"
            initrd_iso = ""
            if reference:
                initrd_iso = str(HANDLERS[metadata.handler].get("initrd_iso", ""))
            result = stage_media(
                self.workspace,
                StageRequest(
                    iso_path=source_path,
                    target=target,
                    category=metadata.category,
                    family=metadata.family,
                    slug=media_id,
                    payloads=inspection.payloads,
                    dry_run=dry_run,
                    overwrite=overwrite,
                    reference=reference,
                    initrd_iso=initrd_iso,
                ),
            )
            record.sha256 = record.sha256 or result.sha256
            record.targets[target] = TargetState(
                staged=not dry_run,
                path=deployment_path(target, metadata.category, metadata.family, media_id),
                payloads={role: str(path) for role, path in result.payload_paths.items()},
                iso_mode=result.iso_mode,
                source_iso=result.source_iso,
            )
            staged_paths[target] = str(result.staged_dir)

        if dry_run:
            return AddMediaResult(media_id=media_id, targets=tuple(targets), staged_paths=staged_paths, sha256=record.sha256, dry_run=True)

        problems = record.validate(set(self.app.rules.categories))
        if problems:
            raise ValidationError("records produced by this add-media run are invalid", problems)
        self.app.manifest.add(record)
        self.app.save_manifest()
        return AddMediaResult(media_id=media_id, targets=tuple(targets), staged_paths=staged_paths, sha256=record.sha256, dry_run=False)

    def _iso_is_served(self, source: Path) -> bool:
        """Return whether a source ISO can be fetched from the configured repository.

        Args:
            source: Absolute source ISO path.

        Returns:
            True when ``[sources]`` is configured and the ISO lives inside it.
        """
        settings = self.app.settings
        if not settings.sources_mount or not settings.sources_http_prefix:
            return False
        try:
            source.relative_to(Path(settings.sources_mount).resolve())
        except ValueError:
            return False
        return True

    def _registered_identifier(self, iso_path: Path, metadata: MediaMetadata, size_bytes: int) -> str:
        """Return the id an already-registered copy of this image is stored under.

        Identifiers can gain or lose segments when classification rules change.
        Matching the source image - same file name, byte size and classification -
        keeps the identifier a record was registered under, so re-adding an image
        that predates the current rules updates that record instead of creating a
        second one beside it.

        Args:
            iso_path: Source image being added.
            metadata: Classification result for the image.
            size_bytes: Source image size.

        Returns:
            The registered identifier, or an empty string when the image is new.
        """
        filename = iso_path.name
        for record in self.app.manifest.records.values():
            same_image = record.iso_filename == filename and record.iso_size == size_bytes
            same_classification = record.distro == metadata.distro and record.version == metadata.version and record.arch == metadata.arch
            if same_image and same_classification:
                return record.media_id
        return ""

    def remove(self, media_id: str, targets: tuple[str, ...], *, dry_run: bool = False) -> list[str]:
        """Remove staged media for the given targets.

        Args:
            media_id: Media identifier.
            targets: Targets to unstage.
            dry_run: Report without deleting.

        Returns:
            Directories removed, or would-be removed for a dry run.

        Raises:
            ValidationError: If the media id is unknown.
        """
        record = self.app.manifest.records.get(media_id)
        if record is None:
            raise ValidationError(f"unknown media id: {media_id}")
        removed: list[str] = []
        for target in targets:
            state = record.targets.get(target)
            if state is None or not state.staged:
                continue
            if not dry_run:
                prune(self.workspace, target, record.category, record.family, record.media_id)
                record.targets.pop(target, None)
            removed.append(f"{target}:{record.category}/{record.family}/{record.media_id}")
        if dry_run:
            return removed
        if record.targets:
            self.app.manifest.add(record)
        else:
            self.app.manifest.remove(media_id)
        self.app.save_manifest()
        return removed

    def validate(self) -> list[str]:
        """Validate every manifest record."""
        return self.app.manifest.validate(set(self.app.rules.categories))

    def categories(self) -> list[tuple[str, str, int]]:
        """Return (id, label, order) for every configured category."""
        rows = [(key, self.app.rules.category_label(key), self.app.rules.category_order(key)) for key in self.app.rules.categories]
        rows.sort(key=lambda row: (row[2], row[0]))
        return rows

    def storage_requirement(self, targets: tuple[str, ...]) -> int:
        """Return the bytes needed to stage media for the given targets."""
        total = 0
        for record in self.app.manifest.records.values():
            for target in targets:
                state = record.targets.get(target, TargetState())
                if not state.staged:
                    continue
                if state.iso_mode == "reference":
                    continue
                total += record.iso_size
        return total

    def _view(self, record: MediaRecord) -> MediaView:
        """Convert a manifest record to a view."""
        targets = []
        for target in TARGETS:
            state = record.targets.get(target, TargetState())
            if target == "usb":
                supported = record.capabilities.usb and record.handler in DEPLOYABLE_HANDLERS
            else:
                supported = record.capabilities.pxe and record.handler in DEPLOYABLE_HANDLERS
            detail = ""
            if not supported:
                detail = "unsupported" if record.handler not in DEPLOYABLE_HANDLERS else "capability not detected"
            elif not state.staged:
                detail = STATUS_NOT_STAGED
            targets.append(TargetStatus(target=target, staged=state.staged, supported=supported, detail=detail or "staged"))
        return MediaView(
            media_id=record.media_id,
            name=record.name,
            category=record.category,
            family=record.family,
            distro=record.distro,
            version=record.version,
            arch=record.arch,
            handler=record.handler,
            iso_filename=record.iso_filename,
            iso_size=record.iso_size,
            sha256=record.sha256,
            profiles=tuple(record.profiles),
            bios=record.capabilities.bios,
            uefi=record.capabilities.uefi,
            targets=tuple(targets),
            notes=tuple(record.notes),
            usb_path=record.targets.get("usb", TargetState()).path,
            pxe_path=record.targets.get("pxe", TargetState()).path,
            pxe_iso_mode=record.targets.get("pxe", TargetState()).iso_mode,
            source_iso=record.targets.get("pxe", TargetState()).source_iso,
        )

    def _handler_for(self, iso_path: Path) -> str:
        """Return the layout handler for an image."""
        from provisioning.media.detect import classify

        return classify(inspect_iso(iso_path), self.app.rules).handler
