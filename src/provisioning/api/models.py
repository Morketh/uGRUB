"""Typed request and result models for the automation API.

These models are intentionally plain dataclasses: they serialise to JSON for the
CLI, render directly in the Textual widgets, and can be consumed by external
automation without importing any presentation code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

GIB = 1024**3

STATUS_AVAILABLE = "available"
STATUS_UNSUPPORTED = "unsupported"
STATUS_NOT_STAGED = "not-staged"
STATUS_UNKNOWN = "unknown"


def utc_now() -> str:
    """Return the current UTC timestamp in ISO 8601 form."""
    return datetime.now(UTC).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class TargetStatus:
    """Per-target availability of one media record.

    Attributes:
        target: ``usb`` or ``pxe``.
        staged: Whether the media is staged for this target.
        supported: Whether the media can technically be deployed there.
        detail: Reason for the status, suitable for display.
    """

    target: str
    staged: bool
    supported: bool
    detail: str = ""

    @property
    def status(self) -> str:
        """Return the coarse status token used by the UI."""
        if not self.supported:
            return STATUS_UNSUPPORTED
        if not self.staged:
            return STATUS_NOT_STAGED
        return STATUS_AVAILABLE


@dataclass(frozen=True)
class PartitionView:
    """One partition of a USB device.

    Attributes:
        path: Device node.
        size_bytes: Size in bytes.
        filesystem: Filesystem type.
        label: Filesystem label.
        uuid: Filesystem UUID.
        mountpoints: Mount points.
        kind: lsblk type.
    """

    path: str
    size_bytes: int
    filesystem: str = ""
    label: str = ""
    uuid: str = ""
    mountpoints: tuple[str, ...] = ()
    kind: str = "part"

    @property
    def size_gib(self) -> float:
        """Return the size in GiB."""
        return self.size_bytes / GIB


@dataclass(frozen=True)
class UsbDeviceView:
    """Read-only view of one whole block device.

    Attributes:
        path: Device node.
        name: Kernel name.
        sysfs: Canonical sysfs path.
        major_minor: Kernel major:minor.
        size_bytes: Capacity.
        model: Model string.
        vendor: Vendor string.
        serial: Serial number.
        wwn: World wide name.
        transport: Transport.
        removable: Removable flag.
        read_only: Read-only flag.
        partition_table: Partition table type.
        partitions: Nested partitions.
        eligible: Whether every safety gate passed.
        blocked_by: Safety refusals.
        token: Confirmation token derived from identity.
    """

    path: str
    name: str
    sysfs: str
    major_minor: str
    size_bytes: int
    model: str = ""
    vendor: str = ""
    serial: str = ""
    wwn: str = ""
    transport: str = ""
    removable: bool = False
    read_only: bool = False
    partition_table: str = ""
    partitions: tuple[PartitionView, ...] = ()
    eligible: bool = False
    blocked_by: tuple[str, ...] = ()
    token: str = ""

    @property
    def size_gib(self) -> float:
        """Return the capacity in GiB."""
        return self.size_bytes / GIB

    @property
    def identity_line(self) -> str:
        """Return a one line identity summary."""
        return f"{self.vendor} {self.model}".strip() + f" {self.size_gib:.1f} GiB" + (f" serial {self.serial}" if self.serial else "")


@dataclass(frozen=True)
class MediaView:
    """One media record with per-target availability.

    Attributes:
        media_id: Stable identifier.
        name: Display name.
        category: Menu category.
        family: OS family.
        distro: Distribution.
        version: Version.
        arch: Architecture.
        handler: Layout adapter.
        iso_filename: Source ISO filename.
        iso_size: Source ISO size in bytes.
        sha256: Source checksum.
        profiles: Applicable provisioning profiles.
        bios: BIOS boot support.
        uefi: UEFI boot support.
        targets: Per-target availability.
        notes: Detection notes.
        usb_path: Staged path for USB, empty when not staged.
        pxe_path: Staged path for PXE, empty when not staged.
        pxe_iso_mode: ``copy`` or ``reference`` for the PXE target.
        source_iso: Source ISO path recorded for reference-backed PXE media.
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
    iso_size: int = 0
    sha256: str = ""
    profiles: tuple[str, ...] = ()
    bios: bool = False
    uefi: bool = False
    targets: tuple[TargetStatus, ...] = ()
    notes: tuple[str, ...] = ()
    usb_path: str = ""
    pxe_path: str = ""
    pxe_iso_mode: str = "copy"
    source_iso: str = ""

    @property
    def pxe_is_reference(self) -> bool:
        """Return whether PXE staging keeps the ISO outside the content store."""
        return self.pxe_iso_mode == "reference"

    def target(self, name: str) -> TargetStatus:
        """Return the status for a deployment target."""
        for item in self.targets:
            if item.target == name:
                return item
        return TargetStatus(target=name, staged=False, supported=False, detail="unknown target")

    @property
    def firmware(self) -> str:
        """Return a compact firmware description."""
        parts = [label for label, enabled in (("BIOS", self.bios), ("UEFI", self.uefi)) if enabled]
        return " + ".join(parts) if parts else "none"


@dataclass(frozen=True)
class ProfileView:
    """One provisioning profile.

    Attributes:
        profile_id: Registry identifier.
        label: Display label.
        family: OS family.
        description: Long description.
        preseed_files: Fragments in composition order.
        package_files: Package lists in merge order.
        packages: Resolved package names.
        problems: Validation problems; empty means valid.
        targets: Deployment targets the profile can drive.
    """

    profile_id: str
    label: str
    family: str
    description: str = ""
    preseed_files: tuple[str, ...] = ()
    package_files: tuple[str, ...] = ()
    packages: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()
    targets: tuple[str, ...] = ("usb", "pxe")

    @property
    def valid(self) -> bool:
        """Return whether the profile composed cleanly."""
        return not self.problems


@dataclass(frozen=True)
class StepView:
    """One deployment step.

    Attributes:
        index: Position.
        description: What it does.
        argv: Command, empty for pure Python steps.
        target: Device or path acted on.
        destructive: Whether it destroys data.
        verify: Verification description.
    """

    index: int
    description: str
    argv: tuple[str, ...] = ()
    target: str = ""
    destructive: bool = False
    verify: str = ""


@dataclass(frozen=True)
class DeploymentPlanView:
    """A deployment plan for one target.

    Attributes:
        target: ``usb`` or ``pxe``.
        device: Device path for USB plans, empty for PXE.
        mount_root: Mount root for USB plans.
        token: Authorization token for USB plans.
        steps: Ordered steps.
        artifacts: Relative artifact paths.
        warnings: Non-fatal observations.
        problems: Validation problems.
        storage_bytes: Estimated storage requirement.
        http_base: HTTP endpoint used by a PXE plan.
    """

    target: str
    device: str = ""
    mount_root: str = ""
    token: str = ""
    steps: tuple[StepView, ...] = ()
    artifacts: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()
    storage_bytes: int = 0
    http_base: str = ""

    @property
    def valid(self) -> bool:
        """Return whether the plan has no validation problems."""
        return not self.problems

    @property
    def destructive_steps(self) -> tuple[StepView, ...]:
        """Return only the steps that destroy data."""
        return tuple(step for step in self.steps if step.destructive)


@dataclass(frozen=True)
class BootloaderEntry:
    """One bootloader file in the TFTP inventory.

    Attributes:
        name: File name.
        firmware: ``bios`` or ``uefi``.
        architecture: Architecture such as ``x86_64``.
        path: Absolute path.
        exists: Whether the file is present.
        size_bytes: File size, zero when absent.
        sha256: Checksum, empty when absent.
        status: ``present``, ``missing`` or ``unreadable``.
        note: Operator-facing remark.
    """

    name: str
    firmware: str
    architecture: str
    path: str
    exists: bool
    size_bytes: int = 0
    sha256: str = ""
    status: str = "missing"
    note: str = ""


@dataclass(frozen=True)
class ServiceView:
    """Observation of one PXE service.

    Attributes:
        name: Service name such as ``dnsmasq``.
        container: Expected container name.
        configured: Whether configuration exists in the store.
        state: Observed state, ``unknown`` when it cannot be observed.
        ports: Published or listened ports.
        mounts: Bind mounts.
        note: Why the state is unknown, when it is.
    """

    name: str
    container: str
    configured: bool
    state: str = "unknown"
    ports: tuple[str, ...] = ()
    mounts: tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class DiagnosticCheck:
    """One diagnostic result.

    Attributes:
        check_id: Stable identifier.
        description: What was checked.
        status: ``pass``, ``warn``, ``fail`` or ``skip``.
        detail: Evidence or explanation.
    """

    check_id: str
    description: str
    status: str
    detail: str = ""


@dataclass(frozen=True)
class PxeConfigView:
    """PXE configuration and artifact state.

    Attributes:
        http_base: Configured HTTP origin.
        tftp_server: Configured TFTP address.
        interface: Configured interface.
        network: Proxy-DHCP network.
        netmask: Network mask.
        media_count: Media staged for PXE.
        preseed_files: Generated preseed files.
        menus: Generated menu paths by firmware.
        dnsmasq_path: Generated dnsmasq configuration path.
        dnsmasq_present: Whether that file exists.
        validation: Problems found in the generated artifacts.
        warnings: Non-fatal notes.
    """

    http_base: str
    tftp_server: str
    interface: str
    network: str
    netmask: str
    media_count: int = 0
    preseed_files: tuple[str, ...] = ()
    menus: tuple[tuple[str, str], ...] = ()
    dnsmasq_path: str = ""
    dnsmasq_present: bool = False
    validation: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def valid(self) -> bool:
        """Return whether the generated artifacts validated."""
        return not self.validation


@dataclass(frozen=True)
class DashboardView:
    """Aggregated state for the dashboard.

    Attributes:
        media_total: Registered media records.
        media_by_category: Counts per category.
        media_usb_staged: Records staged for USB.
        media_pxe_staged: Records staged for PXE.
        profiles_total: Registered profiles.
        profiles_invalid: Profiles with validation problems.
        usb_devices: Discovered block devices.
        usb_eligible: Devices that pass every safety gate.
        usb_error: Discovery error, empty when discovery succeeded.
        pxe: PXE configuration view.
        bootloaders: Bootloader inventory.
        menu_validation: Menu validation problems.
        recent_operations: Most recent operations, newest first.
        warnings: Aggregated warnings.
    """

    media_total: int = 0
    media_by_category: dict[str, int] = field(default_factory=dict)
    media_usb_staged: int = 0
    media_pxe_staged: int = 0
    profiles_total: int = 0
    profiles_invalid: int = 0
    usb_devices: tuple[UsbDeviceView, ...] = ()
    usb_eligible: int = 0
    usb_error: str = ""
    pxe: PxeConfigView | None = None
    bootloaders: tuple[BootloaderEntry, ...] = ()
    menu_validation: tuple[str, ...] = ()
    recent_operations: tuple[OperationRecord, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class OperationRecord:
    """One recorded operation.

    Attributes:
        operation_id: Time ordered identifier.
        kind: Operation type, for example ``usb.execute``.
        target: ``usb``, ``pxe`` or empty.
        status: ``ok``, ``failed``, ``planned`` or ``running``.
        started: ISO 8601 start time.
        finished: ISO 8601 end time, empty while running.
        summary: Short human readable summary.
        media: Media ids involved.
        profile: Profile id, when relevant.
        device: Device path, when relevant.
        steps: Step descriptions executed.
        problems: Validation or failure problems.
        recovery: Path to a recovery report, when one was written.
    """

    operation_id: str
    kind: str
    status: str
    started: str
    finished: str = ""
    target: str = ""
    summary: str = ""
    media: tuple[str, ...] = ()
    profile: str = ""
    device: str = ""
    steps: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()
    recovery: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON serialisable representation."""
        return {
            "operation_id": self.operation_id,
            "kind": self.kind,
            "target": self.target,
            "status": self.status,
            "started": self.started,
            "finished": self.finished,
            "summary": self.summary,
            "media": list(self.media),
            "profile": self.profile,
            "device": self.device,
            "steps": list(self.steps),
            "problems": list(self.problems),
            "recovery": self.recovery,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OperationRecord:
        """Build a record from a JSON object."""
        return cls(
            operation_id=str(data.get("operation_id", "")),
            kind=str(data.get("kind", "")),
            status=str(data.get("status", "")),
            started=str(data.get("started", "")),
            finished=str(data.get("finished", "")),
            target=str(data.get("target", "")),
            summary=str(data.get("summary", "")),
            media=tuple(data.get("media", [])),
            profile=str(data.get("profile", "")),
            device=str(data.get("device", "")),
            steps=tuple(data.get("steps", [])),
            problems=tuple(data.get("problems", [])),
            recovery=str(data.get("recovery", "")),
        )
