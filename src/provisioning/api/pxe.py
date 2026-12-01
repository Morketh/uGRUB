"""PXE service: configuration, bootloaders, artifacts and diagnostics."""

from __future__ import annotations

import hashlib
import json
import os
import socket
from dataclasses import dataclass
from pathlib import Path

from provisioning.api.application import ProvisioningApplication
from provisioning.api.media import MediaService
from provisioning.api.menus import MenuService, grub_options
from provisioning.api.models import (
    BootloaderEntry,
    DeploymentPlanView,
    DiagnosticCheck,
    PxeConfigView,
    ServiceView,
)
from provisioning.deployment.usb_device import SubprocessRunner
from provisioning.errors import ProvisioningError
from provisioning.grub.generate import GrubOptions

TFTP_DIR = "tftp"


@dataclass(frozen=True)
class BootloaderSpec:
    """Expected bootloader payload.

    Attributes:
        name: File name inside the TFTP root.
        firmware: ``bios`` or ``uefi``.
        architecture: Target architecture.
        note: Operational remark shown with the inventory.
    """

    name: str
    firmware: str
    architecture: str
    note: str = ""


BOOTLOADERS: tuple[BootloaderSpec, ...] = (
    BootloaderSpec("grubnetx64.efi", "uefi", "x86_64", "primary UEFI network loader, produced by grub-mknetdir"),
    BootloaderSpec("grubx64.efi", "uefi", "x86_64", "optional alternate loader name"),
    BootloaderSpec("pxelinux.0", "bios", "i386", "legacy BIOS chainloader from syslinux-common"),
    BootloaderSpec("ldlinux.c32", "bios", "i386", "required by pxelinux.0"),
    BootloaderSpec("menu.c32", "bios", "i386", "optional legacy BIOS menu module"),
)


class PxeService:
    """PXE operations shared by the CLI, TUI and automation."""

    def __init__(self, application: ProvisioningApplication, *, runner=None) -> None:  # noqa: ANN001
        """Bind the service.

        Args:
            application: Shared application service.
            runner: Optional command runner for observational service queries.
        """
        self.app = application
        self.menus = MenuService(application)
        self.media = MediaService(application)
        self.runner = runner or SubprocessRunner()

    @property
    def store(self) -> Path:
        """Return the content store root that the HTTP server reads."""
        return self.app.workspace.root

    def tftp_root(self) -> Path:
        """Return the TFTP payload directory inside the store."""
        return self.store / TFTP_DIR

    def config(self, options: GrubOptions | None = None) -> PxeConfigView:
        """Return the PXE configuration and generated artifact state."""
        settings = self.app.settings
        options = options or grub_options(self.app)
        menus = []
        for firmware in ("bios", "uefi"):
            path = self.store / "generated" / "pxe" / firmware / "grub.cfg"
            menus.append((firmware, str(path)))
        preseed_files = sorted(path.name for path in (self.store / "preseed").glob("*.cfg")) if (self.store / "preseed").is_dir() else []
        validation: list[str] = []
        if self.app.manifest.records:
            try:
                validation.extend(self.menus.validate(("pxe",), options))
            except ProvisioningError as exc:
                validation.append(str(exc))
        warnings: list[str] = []
        if not self.media.views("pxe"):
            warnings.append("no media is staged for PXE; generated menus will only contain power entries")
        if not any(Path(path).is_file() for _, path in menus):
            warnings.append("no network menu has been generated yet")
        dnsmasq = self.store / "generated" / "pxe" / "dnsmasq.conf"
        return PxeConfigView(
            http_base=settings.http_base,
            tftp_server=settings.tftp_server,
            interface=settings.interface,
            network=settings.network,
            netmask=settings.netmask,
            media_count=len(self.media.views("pxe")),
            preseed_files=tuple(preseed_files),
            menus=tuple(menus),
            dnsmasq_path=str(dnsmasq),
            dnsmasq_present=dnsmasq.is_file(),
            validation=tuple(validation),
            warnings=tuple(warnings),
        )

    def bootloaders(self) -> list[BootloaderEntry]:
        """Return the TFTP bootloader inventory."""
        root = self.tftp_root()
        entries: list[BootloaderEntry] = []
        for spec in BOOTLOADERS:
            path = root / spec.name
            exists = path.is_file()
            size = path.stat().st_size if exists else 0
            checksum = _sha256(path) if exists else ""
            entries.append(
                BootloaderEntry(
                    name=spec.name,
                    firmware=spec.firmware,
                    architecture=spec.architecture,
                    path=str(path),
                    exists=exists,
                    size_bytes=size,
                    sha256=checksum,
                    status="present" if exists else "missing",
                    note=spec.note,
                )
            )
        return entries

    def missing_bootloaders(self) -> list[str]:
        """Return a report of bootloaders required for the configured menus."""
        entries = self.bootloaders()
        required_uefi = "grubnetx64.efi"
        required_bios = {"pxelinux.0", "ldlinux.c32"}
        problems: list[str] = []
        by_name = {entry.name: entry for entry in entries}
        if not by_name[required_uefi].exists:
            problems.append(f"missing UEFI loader: {by_name[required_uefi].path}")
        for name in sorted(required_bios):
            if not by_name[name].exists:
                problems.append(f"missing BIOS loader: {by_name[name].path}")
        problems.append("Secure Boot is not supported by these loaders: signed shim/GRUB binaries must be supplied separately")
        return problems

    def plan(self, options: GrubOptions | None = None) -> DeploymentPlanView:
        """Return the PXE artifact plan."""
        options = options or grub_options(self.app)
        plan = self.menus.plan("pxe", options)
        problems = list(plan.validate())
        return DeploymentPlanView(
            target="pxe",
            artifacts=tuple(artifact.relative_path for artifact in plan.artifacts),
            warnings=tuple(plan.warnings),
            problems=tuple(problems),
            storage_bytes=self.media.storage_requirement(("pxe",)),
            http_base=options.http_base,
        )

    def apply(self, options: GrubOptions | None = None, *, dry_run: bool = False) -> list[Path]:
        """Generate and write PXE artifacts into the content store.

        Args:
            options: Renderer options.
            dry_run: Report destinations without writing.

        Returns:
            Paths written, or would-be paths for a dry run.
        """
        options = options or grub_options(self.app)
        return self.menus.write(("pxe",), options, dry_run=dry_run)

    def menu_preview(self, firmware: str, options: GrubOptions | None = None) -> str:
        """Return a rendered network menu for preview."""
        return self.menus.preview("pxe", firmware, options or grub_options(self.app))

    def diagnostics(self, *, probe_network: bool = False, timeout: float = 1.0) -> list[DiagnosticCheck]:
        """Run read-only diagnostics.

        Args:
            probe_network: Attempt TCP connections to the configured endpoints.
            timeout: Connection timeout in seconds.

        Returns:
            One check per diagnostic. Nothing here changes configuration.
        """
        settings = self.app.settings
        checks: list[DiagnosticCheck] = []

        host, _, port = settings.http_base.partition(":")
        checks.append(DiagnosticCheck("http-config", "HTTP endpoint configured", "pass" if host else "fail", f"{host or 'unset'} port {port or '80'}"))
        checks.append(_probe_check("http-reachable", f"HTTP reachable at {settings.http_base}", host, port or "80", probe_network, timeout))

        checks.append(DiagnosticCheck("tftp-config", "TFTP server configured", "pass" if settings.tftp_server else "fail", settings.tftp_server or "unset"))
        checks.append(_probe_check("tftp-reachable", f"TFTP reachable at {settings.tftp_server}", settings.tftp_server, "69", probe_network, timeout))

        entries = {entry.name: entry for entry in self.bootloaders()}
        if entries["grubnetx64.efi"].exists:
            checks.append(DiagnosticCheck("loader-uefi", "UEFI network loader present", "pass", entries["grubnetx64.efi"].path))
        else:
            checks.append(DiagnosticCheck("loader-uefi", "UEFI network loader present", "fail", f"missing {entries['grubnetx64.efi'].path}"))
        bios_missing = [name for name in ("pxelinux.0", "ldlinux.c32") if not entries[name].exists]
        if bios_missing:
            checks.append(DiagnosticCheck("loader-bios", "BIOS chainloader present", "fail", f"missing {', '.join(bios_missing)}"))
        else:
            checks.append(DiagnosticCheck("loader-bios", "BIOS chainloader present", "pass", "pxelinux.0 and ldlinux.c32 found"))

        dnsmasq = self.store / "generated" / "pxe" / "dnsmasq.conf"
        if dnsmasq.is_file():
            text = dnsmasq.read_text(encoding="utf-8", errors="replace")
            has_proxy = "proxy" in text
            has_boot = "dhcp-boot" in text
            status = "pass" if has_proxy and has_boot else "warn"
            detail = f"{dnsmasq} (proxy={'yes' if has_proxy else 'no'}, dhcp-boot={'yes' if has_boot else 'no'})"
            checks.append(DiagnosticCheck("dnsmasq-config", "dnsmasq proxy configuration", status, detail))
        else:
            checks.append(DiagnosticCheck("dnsmasq-config", "dnsmasq proxy configuration", "warn", f"not generated: {dnsmasq}"))

        generated_menus = [self.store / "generated" / "pxe" / firmware / "grub.cfg" for firmware in ("bios", "uefi")]
        missing_menus = [str(path) for path in generated_menus if not path.is_file()]
        if missing_menus:
            checks.append(DiagnosticCheck("menus", "Network menus generated", "warn", f"missing {', '.join(missing_menus)}"))
        else:
            checks.append(DiagnosticCheck("menus", "Network menus generated", "pass", "bios and uefi menus present"))

        try:
            problems = self.menus.validate(("pxe",), grub_options(self.app))
        except ProvisioningError as exc:
            problems = [str(exc)]
        checks.append(DiagnosticCheck("menu-validate", "Menu references validate", "pass" if not problems else "fail", "; ".join(problems) or "no problems"))

        missing_preseed = [
            profile_id
            for record in self.app.manifest.records.values()
            if record.targets.get("pxe") is not None and record.capabilities.unattended
            for profile_id in record.profiles
            if not (self.store / "preseed" / f"{profile_id}.cfg").is_file()
        ]
        if missing_preseed:
            checks.append(
                DiagnosticCheck("preseed", "Preseed files for unattended entries", "warn", f"missing profiles: {', '.join(sorted(set(missing_preseed)))}")
            )
        else:
            checks.append(DiagnosticCheck("preseed", "Preseed files for unattended entries", "pass", "all referenced files present"))

        media_problems: list[str] = []
        for record in self.app.manifest.records.values():
            state = record.targets.get("pxe")
            if state is None or not state.staged:
                continue
            directory = self.store / state.path
            if not directory.is_dir():
                media_problems.append(f"{record.media_id}: missing {directory}")
        checks.append(
            DiagnosticCheck(
                "media-paths", "PXE media paths exist", "pass" if not media_problems else "fail", "; ".join(media_problems) or "all staged paths exist"
            )
        )

        source_problems: list[str] = []
        reference_count = 0
        for record in self.app.manifest.records.values():
            state = record.targets.get("pxe")
            if state is None or not state.staged or state.iso_mode != "reference":
                continue
            reference_count += 1
            source = Path(state.source_iso)
            if not source.is_file():
                source_problems.append(f"{record.media_id}: source ISO missing ({state.source_iso})")
            elif not os.access(source, os.R_OK):
                source_problems.append(f"{record.media_id}: source ISO not readable ({state.source_iso})")
        if reference_count == 0:
            checks.append(DiagnosticCheck("iso-sources", "Referenced source ISOs readable", "skip", "no PXE media is staged by reference"))
        else:
            detail = "; ".join(source_problems) or f"{reference_count} source ISO reference(s) readable"
            checks.append(DiagnosticCheck("iso-sources", "Referenced source ISOs readable", "fail" if source_problems else "pass", detail))

        checks.append(
            DiagnosticCheck("dhcp-options", "Upstream DHCP options 66/67", "skip", "cannot be observed without a DHCP lease capture; verify on the router")
        )
        checks.append(DiagnosticCheck("nfs-store", "NFS content store", "skip", "NFS export is mounted outside this repository; no local check is possible"))
        return checks

    def services(self, *, observe: bool = False) -> list[ServiceView]:
        """Return observational state for the PXE services.

        Args:
            observe: Query the container runtime. Never starts or stops anything.

        Returns:
            One entry per service. ``state`` stays ``unknown`` when it cannot be observed.
        """
        compose = self.app.repository / "pxe" / "compose.yaml"
        dnsmasq_conf = self.store / "generated" / "pxe" / "dnsmasq.conf"
        entries = [
            ServiceView(
                name="http",
                container="ugrub-http",
                configured=compose.is_file(),
                ports=("8080/tcp",),
                mounts=(f"{self.store}:/srv:ro",),
                note="serves media, preseed and the network menu",
            ),
            ServiceView(
                name="tftp",
                container="ugrub-tftp",
                configured=compose.is_file() and self.tftp_root().is_dir(),
                ports=("69/udp",),
                mounts=(f"{self.tftp_root()}:/srv/tftp:ro",),
                note="serves the bootloader payloads",
            ),
            ServiceView(
                name="dnsmasq",
                container="ugrub-dnsmasq",
                configured=dnsmasq_conf.is_file(),
                ports=("67/udp", "69/udp"),
                mounts=(f"{dnsmasq_conf}:/etc/dnsmasq.conf:ro",),
                note="proxy DHCP only; never allocates leases",
            ),
        ]
        if not observe:
            return entries
        observed = self._observe_containers()
        return [
            ServiceView(
                name=entry.name,
                container=entry.container,
                configured=entry.configured,
                state=observed.get(entry.container, "unknown"),
                ports=entry.ports,
                mounts=entry.mounts,
                note=entry.note,
            )
            for entry in entries
        ]

    def clients(self) -> tuple[list[dict[str, str]], str]:
        """Return recorded PXE clients and an explanation of the empty state.

        Returns:
            Always an empty list plus the reason: this project has no DHCP lease
            or client inventory source, so client discovery is not implemented.
        """
        return [], (
            "No PXE client inventory source is configured. dnsmasq runs in proxy mode and stores no leases; "
            "record clients externally (router lease table or a DHCP log) and feed them in before this view can list them."
        )

    def _observe_containers(self) -> dict[str, str]:
        """Query the container runtime for service state, tolerating absence.

        Returns:
            Mapping of container name to observed state. Empty when the runtime
            is unavailable, which leaves every service reported as unknown.
        """
        compose = self.app.repository / "pxe" / "compose.yaml"
        try:
            result = self.runner.run(["docker", "compose", "-f", str(compose), "ps", "--format", "json"], timeout=20)
        except Exception:  # pragma: no cover - defensive, runner errors
            return {}
        if not result.ok:
            return {}
        states: dict[str, str] = {}
        for line in result.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            name = str(payload.get("Name") or payload.get("name") or "")
            state = str(payload.get("State") or payload.get("state") or "unknown")
            if name:
                states[name] = state
        return states


def _sha256(path: Path) -> str:
    """Return the SHA-256 checksum of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _probe_check(check_id: str, description: str, host: str, port: str, probe: bool, timeout: float) -> DiagnosticCheck:
    """Return a reachability check, skipped unless probing is requested."""
    if not probe:
        return DiagnosticCheck(check_id, description, "skip", "not probed; run diagnostics with network probing enabled")
    if not host:
        return DiagnosticCheck(check_id, description, "fail", "no host configured")
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return DiagnosticCheck(check_id, description, "pass", f"connected to {host}:{port}")
    except OSError as exc:
        return DiagnosticCheck(check_id, description, "fail", f"{host}:{port} unreachable: {exc}")
