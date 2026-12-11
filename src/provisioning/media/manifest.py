"""Media manifest: the single source of truth for menu generation."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from provisioning.errors import ValidationError

TARGETS = ("usb", "pxe")
ISO_MODES = ("copy", "reference")
REQUIRED_TEXT_FIELDS = ("media_id", "name", "category", "family", "distro", "version", "arch", "handler", "iso_filename")
EDITION_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


@dataclass
class BootCapabilities:
    """Per-media boot and deployment capabilities.

    Attributes:
        bios: Image can boot on legacy BIOS.
        uefi: Image can boot on UEFI firmware.
        usb: Image is deployable to removable media.
        pxe: Image is deployable over the network.
        normal: A normal interactive install entry can be generated.
        unattended: An unattended entry can be generated.
    """

    bios: bool = False
    uefi: bool = False
    usb: bool = False
    pxe: bool = False
    normal: bool = False
    unattended: bool = False

    def validate(self) -> list[str]:
        """Return problems with this capability set."""
        problems: list[str] = []
        if not self.bios and not self.uefi:
            problems.append("media has no boot firmware path (bios and uefi are both false)")
        if self.unattended and not (self.usb or self.pxe):
            problems.append("unattended entries require at least one deployment target")
        return problems


@dataclass
class TargetState:
    """Staging state for one deployment target.

    Attributes:
        staged: Whether the deployable artifacts for this target exist.
        path: Relative path of the staged directory inside the workspace.
        payloads: Mapping of payload role to path relative to the staged directory.
        menu_entries: Number of menu entries generated for this target.
        iso_mode: ``copy`` when the ISO lives in the workspace, ``reference``
            when only the payloads are stored and the source stays outside.
        source_iso: Absolute path of the source ISO for reference-backed media.
    """

    staged: bool = False
    path: str = ""
    payloads: dict[str, str] = field(default_factory=dict)
    menu_entries: int = 0
    iso_mode: str = "copy"
    source_iso: str = ""

    def validate(self, target: str) -> list[str]:
        """Return problems with this target state."""
        problems: list[str] = []
        if self.staged and not self.path:
            problems.append(f"{target}: staged media has no path")
        if self.path:
            if Path(self.path).is_absolute():
                problems.append(f"{target}: path must be relative, got {self.path}")
            if ".." in Path(self.path).parts:
                problems.append(f"{target}: path traversal in {self.path}")
        for role, payload in self.payloads.items():
            if Path(payload).is_absolute() or ".." in Path(payload).parts:
                problems.append(f"{target}: payload {role!r} escapes the media directory: {payload}")
        if self.iso_mode not in ISO_MODES:
            problems.append(f"{target}: unknown iso_mode {self.iso_mode!r}; expected one of {', '.join(ISO_MODES)}")
        if self.iso_mode == "reference":
            if not self.source_iso:
                problems.append(f"{target}: reference-backed media needs a source_iso path")
            elif not Path(self.source_iso).is_absolute():
                problems.append(f"{target}: source_iso must be an absolute path, got {self.source_iso}")
        elif self.source_iso and not Path(self.source_iso).is_absolute():
            problems.append(f"{target}: source_iso must be an absolute path, got {self.source_iso}")
        return problems


@dataclass
class MediaRecord:
    """One media item in the manifest.

    Attributes:
        media_id: Stable identifier derived from family, distro, version and arch.
        name: Display name used in menus.
        category: Menu category.
        family: OS family.
        distro: Distribution slug.
        version: Version string.
        arch: Architecture string.
        edition: Product edition slug, empty when the distribution has no
            edition distinction.
        handler: Layout adapter used to reach boot payloads.
        iso_filename: Source ISO filename.
        iso_size: Source ISO size in bytes.
        sha256: Source ISO checksum.
        capabilities: Boot and deployment capabilities.
        profiles: Provisioning profiles applicable to this media.
        targets: Per-target staging state.
        notes: Detection evidence and caveats.
        auto_install: Whether the source carries an automated-install configuration;
            the Proxmox menu entry only then passes the automation token.
    """

    media_id: str
    name: str
    category: str
    family: str
    distro: str
    version: str
    arch: str
    handler: str
    iso_filename: str
    edition: str = ""
    iso_size: int = 0
    sha256: str = ""
    capabilities: BootCapabilities = field(default_factory=BootCapabilities)
    profiles: list[str] = field(default_factory=list)
    targets: dict[str, TargetState] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    payload_sources: dict[str, str] = field(default_factory=dict)
    auto_install: bool = False

    def to_dict(self) -> dict:
        """Return a JSON serialisable representation.

        Records without an edition omit the key entirely, so saving a manifest
        leaves records that carry no product variant byte-identical to how the
        previous schema wrote them.
        """
        payload = asdict(self)
        if not self.edition:
            payload.pop("edition", None)
        if not self.auto_install:
            payload.pop("auto_install", None)
        return payload

    @classmethod
    def from_dict(cls, data: dict) -> MediaRecord:
        """Build a record from a JSON object.

        Args:
            data: Deserialised JSON object.

        Returns:
            The media record.

        Raises:
            ValidationError: If required fields are missing or malformed.
        """
        missing = [name for name in REQUIRED_TEXT_FIELDS if not str(data.get(name, "")).strip()]
        if missing:
            raise ValidationError(f"media record is missing required fields: {', '.join(missing)}")
        capabilities = BootCapabilities(**data.get("capabilities", {}))
        targets = {name: TargetState(**state) for name, state in data.get("targets", {}).items()}
        return cls(
            media_id=str(data["media_id"]),
            name=str(data["name"]),
            category=str(data["category"]),
            family=str(data["family"]),
            distro=str(data["distro"]),
            version=str(data["version"]),
            arch=str(data["arch"]),
            handler=str(data["handler"]),
            iso_filename=str(data["iso_filename"]),
            edition=str(data.get("edition", "")),
            iso_size=int(data.get("iso_size", 0)),
            sha256=str(data.get("sha256", "")),
            capabilities=capabilities,
            profiles=list(data.get("profiles", [])),
            targets=targets,
            notes=list(data.get("notes", [])),
            payload_sources=dict(data.get("payload_sources", {})),
            auto_install=bool(data.get("auto_install", False)),
        )

    def validate(self, categories: set[str] | None = None) -> list[str]:
        """Return every validation problem for this record."""
        problems: list[str] = []
        for name in REQUIRED_TEXT_FIELDS:
            if not str(getattr(self, name)).strip():
                problems.append(f"missing {name}")
        if categories is not None and self.category not in categories:
            problems.append(f"unknown category {self.category!r}; known: {', '.join(sorted(categories))}")
        if self.sha256 and (len(self.sha256) != 64 or any(c not in "0123456789abcdef" for c in self.sha256.lower())):
            problems.append(f"invalid sha256: {self.sha256!r}")
        if self.edition and not EDITION_SLUG.fullmatch(self.edition):
            problems.append(f"invalid edition slug: {self.edition!r}; expected lowercase segments separated by single dashes")
        if self.iso_size < 0:
            problems.append("negative iso_size")
        problems.extend(self.capabilities.validate())
        unknown_targets = sorted(set(self.targets) - set(TARGETS))
        if unknown_targets:
            problems.append(f"unknown deployment targets: {', '.join(unknown_targets)}")
        for target, state in self.targets.items():
            problems.extend(state.validate(target))
        if self.capabilities.pxe and self.handler == "eltorito_only":
            problems.append("handler eltorito_only cannot be deployed over PXE")
        for role, source in self.payload_sources.items():
            if source.startswith("/") or ".." in Path(source).parts:
                problems.append(f"payload source {role!r} is not a relative in-image path: {source}")
        return problems


@dataclass
class MediaManifest:
    """Collection of media records persisted as JSON.

    Attributes:
        records: Media records keyed by ``media_id``.
        version: Manifest schema version.
    """

    records: dict[str, MediaRecord] = field(default_factory=dict)
    version: int = 1

    @classmethod
    def load(cls, path: Path) -> MediaManifest:
        """Load a manifest, returning an empty manifest when the file is absent."""
        if not path.is_file():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValidationError(f"manifest is not valid JSON: {exc}") from exc
        records: dict[str, MediaRecord] = {}
        for item in data.get("records", []):
            record = MediaRecord.from_dict(item)
            records[record.media_id] = record
        return cls(records=records, version=int(data.get("version", 1)))

    def save(self, path: Path) -> None:
        """Write the manifest, creating parent directories as needed."""
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": self.version, "records": [record.to_dict() for _, record in sorted(self.records.items())]}
        path.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")

    def add(self, record: MediaRecord) -> None:
        """Insert or replace a record."""
        self.records[record.media_id] = record

    def remove(self, media_id: str) -> MediaRecord:
        """Remove and return a record.

        Raises:
            ValidationError: If the media id is unknown.
        """
        if media_id not in self.records:
            raise ValidationError(f"unknown media id: {media_id}")
        return self.records.pop(media_id)

    def find_by_checksum(self, sha256: str) -> MediaRecord | None:
        """Return the record with a matching checksum, if any."""
        for record in self.records.values():
            if record.sha256 and record.sha256 == sha256:
                return record
        return None

    def for_target(self, target: str) -> list[MediaRecord]:
        """Return records staged for a deployment target."""
        if target not in TARGETS:
            raise ValidationError(f"unknown deployment target: {target}")
        return [record for record in self.records.values() if record.targets.get(target, TargetState()).staged]

    def validate(self, categories: set[str] | None = None) -> list[str]:
        """Return every validation problem across the manifest."""
        problems: list[str] = []
        for media_id, record in self.records.items():
            if media_id != record.media_id:
                problems.append(f"record key {media_id!r} does not match media_id {record.media_id!r}")
            problems.extend(f"{media_id}: {problem}" for problem in record.validate(categories))
        return problems
