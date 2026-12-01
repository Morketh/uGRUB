"""Ordered, gated execution of the USB device workflow.

Dry-run is the default. Execution requires an authorization carrying the
device's confirmation token and the identity snapshot taken at authorization
time; both are revalidated before every destructive phase.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from provisioning.deployment.usb_device.discover import SystemProbe, discover_devices, find_device, read_devices
from provisioning.deployment.usb_device.layout import (
    PARTITIONS,
    ROOT_PARTITION,
    PartitionSpec,
    filesystem_command,
    mountpoint_for,
    partition_paths,
)
from provisioning.deployment.usb_device.model import GIB, DeviceIdentity, StepResult, UsbDevice
from provisioning.deployment.usb_device.runner import CommandResult, CommandRunner, SubprocessRunner
from provisioning.deployment.usb_device.safety import SafetyReport, check_device
from provisioning.errors import ProvisioningError
from provisioning.log import get_logger

LOG = get_logger("usb.workflow")
SETTLE_TIMEOUT_SECONDS = 15
MOUNT_TIMEOUT_SECONDS = 60
GRUB_TIMEOUT_SECONDS = 180

StageCallback = Callable[[Path, str], list[Path]]


class UnsafeDeviceError(ProvisioningError):
    """Raised when a device fails a safety gate."""

    def __init__(self, report: SafetyReport) -> None:
        """Keep the full report so the CLI can print every reason."""
        super().__init__(f"device {report.device.path} is not eligible for provisioning")
        self.report = report


class AuthorizationError(ProvisioningError):
    """Raised when authorization is missing, wrong, or no longer valid."""


class IdentityChangedError(ProvisioningError):
    """Raised when the device identity differs from the authorized one."""


class WorkflowFailure(ProvisioningError):
    """Raised when a step fails during execution.

    Attributes:
        report: Human readable recovery report.
        last_success: Description of the last step that succeeded.
        failed_argv: Command that failed.
        exit_code: Exit status of the failed command.
        changed: Device nodes that may have been modified.
    """

    def __init__(self, report: str, *, last_success: str, failed_argv: Sequence[str], exit_code: int, changed: list[str]) -> None:
        super().__init__(report)
        self.report = report
        self.last_success = last_success
        self.failed_argv = tuple(failed_argv)
        self.exit_code = exit_code
        self.changed = changed


@dataclass(frozen=True)
class WorkflowStep:
    """One step of the workflow plan.

    Attributes:
        index: Position in the workflow.
        description: What the step does.
        argv: Exact command, empty for pure Python steps.
        target: Device, partition or path the step acts on.
        destructive: Whether the step destroys data.
        verify: How the step is verified.
        recovery: What an operator should do if the step fails.
    """

    index: int
    description: str
    argv: tuple[str, ...]
    target: str
    destructive: bool
    verify: str
    recovery: str


@dataclass
class WorkflowPlan:
    """A complete, non-executing description of the device workflow.

    Attributes:
        device: Selected device.
        mount_root: Workflow owned mount root.
        token: Confirmation token the operator must supply.
        safety: Safety report for the device.
        steps: Ordered steps.
        warnings: Non-fatal observations.
    """

    device: UsbDevice
    mount_root: str
    token: str
    safety: SafetyReport
    steps: list[WorkflowStep] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def describe(self) -> str:
        """Return a multi-line plan for humans."""
        lines = [*self.device.describe_lines(), "", self.safety.describe(), f"mount root  {self.mount_root}", f"confirmation token  {self.token}", ""]
        for step in self.steps:
            marker = "DESTRUCTIVE" if step.destructive else "step       "
            lines.append(f"{step.index:2d}. {marker} {step.description}")
            if step.argv:
                lines.append(f"    argv: {' '.join(step.argv)}")
            lines.append(f"    target: {step.target}")
            lines.append(f"    verify: {step.verify}")
        lines.extend(f"warning: {warning}" for warning in self.warnings)
        return "\n".join(lines)


@dataclass(frozen=True)
class Authorization:
    """Proof that an operator authorized this exact device.

    Attributes:
        token: Token the operator supplied.
        identity: Device identity at authorization time.
        mount_root: Mount root reserved by the authorization.
    """

    token: str
    identity: DeviceIdentity
    mount_root: str


class UsbWorkflow:
    """Discovery, planning and gated execution for one USB device."""

    def __init__(
        self,
        selector: str,
        *,
        mount_root: str = "/mnt/ugrub",
        runner: CommandRunner | None = None,
        probe: SystemProbe | None = None,
        root_check: Callable[[], bool] | None = None,
        allow_non_removable: bool = False,
        stage_callback: StageCallback | None = None,
    ) -> None:
        """Configure a workflow.

        Args:
            selector: Device node, kernel name or serial number.
            mount_root: Dedicated mount root owned by this workflow.
            runner: Command runner, defaults to the real subprocess runner.
            probe: System probe, defaults to the live system tables.
            root_check: Callable returning whether the process is privileged;
                injectable so tests never need root.
            allow_non_removable: Relax only the removable-media classification.
            stage_callback: Callback that writes menus, themes and media into a
                mounted root and returns the paths it wrote.
        """
        self.selector = selector
        self.mount_root = mount_root.rstrip("/") or "/"
        self.runner = runner or SubprocessRunner()
        self.probe = probe or SystemProbe()
        self._root_check = root_check or _is_root
        self.allow_non_removable = allow_non_removable
        self.stage_callback = stage_callback
        self._mounted: list[tuple[str, str]] = []
        self._steps: list[WorkflowStep] = []
        self._results: list[StepResult] = []

    # -- read only phases ---------------------------------------------------
    def discover(self) -> list[UsbDevice]:
        """Return every whole disk on the system."""
        return discover_devices(self.runner, self.probe)

    def inspect(self) -> UsbDevice:
        """Return the selected device after a fresh enumeration.

        Raises:
            DeviceNotFoundError: If the selector no longer resolves.
        """
        return find_device(self.discover(), self.selector)

    def check(self, device: UsbDevice | None = None) -> SafetyReport:
        """Evaluate safety gates for the device.

        Args:
            device: Device to check, defaults to a fresh inspection.

        Returns:
            The safety report.
        """
        devices = self.discover()
        target = device or find_device(devices, self.selector)
        return check_device(target, devices, self.probe, allow_non_removable=self.allow_non_removable, extra_mount_root=self.mount_root)

    def plan(self) -> WorkflowPlan:
        """Build the workflow plan without touching the device.

        Raises:
            UnsafeDeviceError: If any safety gate refuses the device.
        """
        devices = self.discover()
        device = find_device(devices, self.selector)
        report = check_device(device, devices, self.probe, allow_non_removable=self.allow_non_removable, extra_mount_root=None)
        if not report.eligible:
            raise UnsafeDeviceError(report)

        warnings: list[str] = []
        if self.probe.is_mountpoint(self.mount_root):
            warnings.append(f"mount root {self.mount_root} is already a mount point; execution will refuse it")
        if not Path(self.mount_root).parent.is_dir():
            warnings.append(f"parent of mount root does not exist: {Path(self.mount_root).parent}")

        plan = WorkflowPlan(device=device, mount_root=self.mount_root, token=device.confirmation_token(), safety=report, warnings=warnings)
        plan.steps = self._build_steps(device)
        return plan

    def _build_steps(self, device: UsbDevice) -> list[WorkflowStep]:
        """Return the ordered step list for a device."""
        paths = partition_paths(device.path)
        steps: list[WorkflowStep] = [
            WorkflowStep(
                index=1,
                description=f"write partition table to {device.path}",
                argv=("fdisk", device.path),
                target=device.path,
                destructive=True,
                verify="kernel reports three partitions with the expected sizes",
                recovery="stop; no partition table is restored automatically",
            ),
            WorkflowStep(
                index=2,
                description="wait for udev to publish the new partitions",
                argv=("udevadm", "settle", f"--timeout={SETTLE_TIMEOUT_SECONDS}"),
                target=device.path,
                destructive=False,
                verify="/sys/block entries exist for every partition",
                recovery="re-run udevadm settle, then re-inspect the device",
            ),
        ]
        for index, spec in enumerate(PARTITIONS, start=3):
            steps.append(
                WorkflowStep(
                    index=index,
                    description=f"create {spec.filesystem} filesystem labelled {spec.label} on {paths[spec.label]}",
                    argv=tuple(filesystem_command(spec, paths[spec.label])),
                    target=paths[spec.label],
                    destructive=True,
                    verify=f"blkid reports fstype={spec.filesystem} label={spec.label}",
                    recovery=f"{paths[spec.label]} may be partially written; reformat it manually",
                )
            )
        steps.extend(
            [
                WorkflowStep(
                    index=6,
                    description=f"mount {paths[ROOT_PARTITION.label]} at {self.mount_root}",
                    argv=("mount", paths[ROOT_PARTITION.label], self.mount_root),
                    target=self.mount_root,
                    destructive=False,
                    verify="findmnt reports the expected source for the mount root",
                    recovery="unmount anything this workflow mounted, then inspect by hand",
                ),
                WorkflowStep(
                    index=7,
                    description="stage menus, themes, preseed and media",
                    argv=(),
                    target=self.mount_root,
                    destructive=False,
                    verify="every staged artifact exists and the menu references a verified UUID",
                    recovery="remove staged files and re-run",
                ),
                WorkflowStep(
                    index=8,
                    description=f"install GRUB for BIOS on {device.path}",
                    argv=("grub-install", "--target=i386-pc", f"--boot-directory={self.mount_root}/boot", device.path),
                    target=device.path,
                    destructive=False,
                    verify="grub-install exits zero and writes boot/grub/i386-pc",
                    recovery="the boot area may be partially written; reinstall GRUB manually",
                ),
                WorkflowStep(
                    index=9,
                    description=f"install GRUB for UEFI on {device.path}",
                    argv=(
                        "grub-install",
                        "--target=x86_64-efi",
                        f"--efi-directory={self.mount_root}/boot/efi",
                        f"--boot-directory={self.mount_root}/boot",
                        "--removable",
                        "--no-nvram",
                    ),
                    target=device.path,
                    destructive=False,
                    verify="EFI/BOOT/BOOTX64.EFI exists on the EFI partition",
                    recovery="re-run the UEFI install after checking the EFI partition",
                ),
                WorkflowStep(
                    index=10,
                    description="unmount workflow owned mounts",
                    argv=(),
                    target=self.mount_root,
                    destructive=False,
                    verify="findmnt no longer reports the mount root",
                    recovery="unmount the remaining mounts by hand",
                ),
            ]
        )
        return steps

    # -- authorization ------------------------------------------------------
    def authorize(self, token: str | None) -> Authorization:
        """Validate the operator's confirmation token against live identity.

        Args:
            token: Token typed by the operator.

        Returns:
            The authorization to pass to :meth:`execute`.

        Raises:
            AuthorizationError: If the token is missing or does not match.
        """
        if not token:
            raise AuthorizationError("destructive execution requires a confirmation token derived from the device identity")
        devices = self.discover()
        device = find_device(devices, self.selector)
        expected = device.confirmation_token()
        if token.strip().lower() != expected.lower():
            raise AuthorizationError(f"confirmation token mismatch: expected {expected!r}, got {token!r}")
        report = check_device(device, devices, self.probe, allow_non_removable=self.allow_non_removable, extra_mount_root=None)
        if not report.eligible:
            raise UnsafeDeviceError(report)
        return Authorization(token=token, identity=device.identity, mount_root=self.mount_root)

    # -- execution ----------------------------------------------------------
    def execute(self, authorization: Authorization) -> list[StepResult]:
        """Run the workflow.

        Args:
            authorization: Authorization produced by :meth:`authorize`.

        Returns:
            One result per executed step.

        Raises:
            AuthorizationError: If the process is not privileged or the mount
                root is occupied.
            IdentityChangedError: If the device identity changed.
            WorkflowFailure: If a step fails; a recovery report is attached.
        """
        if not self._root_check():
            raise AuthorizationError("USB hardware execution requires root")
        if self.probe.is_mountpoint(self.mount_root):
            raise AuthorizationError(f"mount root {self.mount_root} is already a mount point; choose an empty dedicated root")
        if Path(self.mount_root).exists() and any(Path(self.mount_root).iterdir()):
            raise AuthorizationError(f"mount root {self.mount_root} is not empty; choose an empty dedicated root")

        Path(self.mount_root).mkdir(parents=True, exist_ok=True)
        LOG.info(
            "usb execution starting",
            extra={"device": self.selector, "mount_root": self.mount_root, "identity": authorization.identity.describe()},
        )
        self._results = []
        step: WorkflowStep | None = None
        try:
            device, paths = self._revalidate(authorization)
            self._run_partitioning(device)
            device, paths = self._revalidate(authorization)
            filesystems = self._format_partitions(paths)
            uuid = filesystems[ROOT_PARTITION.label]["uuid"]
            self._mount_and_stage(paths, uuid)
            self._install_grub(device)
            self._verify_install(device)
            return self._results
        except WorkflowFailure:
            self._safe_cleanup()
            raise
        except ProvisioningError:
            self._safe_cleanup()
            raise
        except Exception as exc:  # pragma: no cover - defensive
            self._safe_cleanup()
            report = self._recovery_report(step, str(exc))
            raise WorkflowFailure(report, last_success=self._last_success(), failed_argv=(), exit_code=1, changed=[]) from exc
        finally:
            self._safe_cleanup()

    def _revalidate(self, authorization: Authorization) -> tuple[UsbDevice, dict[str, str]]:
        """Re-discover the device and compare it with the authorized identity."""
        devices = self.discover()
        try:
            device = find_device(devices, self.selector)
        except Exception:
            stable = authorization.identity.serial or authorization.identity.wwn
            try:
                device = find_device(devices, stable) if stable else None
            except Exception as exc:
                raise IdentityChangedError(f"device {self.selector} disappeared after authorization: {exc}") from exc
            if device is None:
                raise IdentityChangedError(f"device {self.selector} disappeared after authorization") from None
        if device.identity != authorization.identity:
            raise IdentityChangedError(
                f"device identity changed after authorization: authorized {authorization.identity.describe()}, found {device.identity.describe()}"
            )
        report = check_device(device, devices, self.probe, allow_non_removable=self.allow_non_removable, extra_mount_root=self.mount_root)
        if not report.eligible:
            raise UnsafeDeviceError(report)
        return device, partition_paths(device.path)

    def _run_partitioning(self, device: UsbDevice) -> None:
        """Write the partition table and wait for the kernel to catch up."""
        from provisioning.deployment.usb_device.layout import fdisk_script

        self._run(WorkflowStep(0, f"write partition table to {device.path}", ("fdisk", device.path), device.path, True, "", ""), stdin_text=fdisk_script())
        self._run(WorkflowStep(0, "wait for udev", ("udevadm", "settle", f"--timeout={SETTLE_TIMEOUT_SECONDS}"), device.path, False, "", ""))
        self._verify_partitions(device)

    def _verify_partitions(self, device: UsbDevice) -> None:
        """Confirm the kernel exposes three partitions of the expected size."""
        devices = self.discover()
        fresh = find_device(devices, device.name)
        partitions = fresh.partitions
        problems: list[str] = []
        if len(partitions) != len(PARTITIONS):
            problems.append(f"expected {len(PARTITIONS)} partitions, kernel reports {len(partitions)}")
        for spec, partition in zip(PARTITIONS, partitions, strict=False):
            if partition.size_bytes < spec.minimum_bytes:
                problems.append(f"{partition.path} is {partition.size_bytes / GIB:.2f} GiB, expected at least {spec.minimum_bytes / GIB:.2f} GiB")
        if problems:
            report = self._recovery_report(None, "partition verification failed: " + "; ".join(problems))
            raise WorkflowFailure(report, last_success=self._last_success(), failed_argv=(), exit_code=1, changed=[device.path])

    def _format_partitions(self, paths: dict[str, str]) -> dict[str, dict[str, str]]:
        """Create filesystems and resolve their UUIDs and labels."""
        resolved: dict[str, dict[str, str]] = {}
        for spec in PARTITIONS:
            result = self._run(
                WorkflowStep(0, f"mkfs {spec.label}", tuple(filesystem_command(spec, paths[spec.label])), paths[spec.label], True, "", ""),
            )
            del result
            resolved[spec.label] = self._blkid(paths[spec.label], spec)
        return resolved

    def _blkid(self, partition: str, spec: PartitionSpec) -> dict[str, str]:
        """Resolve a partition's UUID, label and filesystem type."""
        result = self.runner.run(["blkid", "-o", "export", partition], timeout=30)
        values: dict[str, str] = {}
        for line in result.stdout.splitlines():
            key, _, value = line.partition("=")
            values[key.strip().lower()] = value.strip()
        if not values.get("uuid"):
            raise WorkflowFailure(
                self._recovery_report(None, f"blkid could not resolve a UUID for {partition}"),
                last_success=self._last_success(),
                failed_argv=result.argv,
                exit_code=result.exit_code or 1,
                changed=[partition],
            )
        if values.get("type", "") != spec.filesystem:
            raise WorkflowFailure(
                self._recovery_report(None, f"{partition} reports filesystem {values.get('type')!r}, expected {spec.filesystem!r}"),
                last_success=self._last_success(),
                failed_argv=result.argv,
                exit_code=1,
                changed=[partition],
            )
        if values.get("label", "") != spec.label:
            raise WorkflowFailure(
                self._recovery_report(None, f"{partition} reports label {values.get('label')!r}, expected {spec.label!r}"),
                last_success=self._last_success(),
                failed_argv=result.argv,
                exit_code=1,
                changed=[partition],
            )
        self._results.append(
            StepResult(len(self._results) + 1, f"resolve identity of {partition}", result.argv, False, 0, f"uuid={values['uuid']} label={spec.label}")
        )
        return values

    def _mount_and_stage(self, paths: dict[str, str], uuid: str) -> None:
        """Mount the MULTIBOOT partition and let the control plane stage it."""
        root = paths[ROOT_PARTITION.label]
        self._mount(root, self.mount_root)
        self._verify_mount(root, self.mount_root)
        efi_dir = Path(mountpoint_for(self.mount_root, PARTITIONS[0]))
        efi_dir.mkdir(parents=True, exist_ok=True)
        self._mount(paths[PARTITIONS[0].label], str(efi_dir))
        self._verify_mount(paths[PARTITIONS[0].label], str(efi_dir))
        if self.stage_callback is None:
            raise WorkflowFailure(
                self._recovery_report(None, "no staging callback configured"),
                last_success=self._last_success(),
                failed_argv=(),
                exit_code=1,
                changed=[root],
            )
        LOG.info("staging usb media", extra={"mount_root": self.mount_root, "uuid": uuid})
        written = self.stage_callback(Path(self.mount_root), uuid)
        self._results.append(StepResult(len(self._results) + 1, "stage media and menus", (), False, 0, detail=f"{len(written)} files"))

    def _mount(self, source: str, target: str) -> None:
        """Mount a partition and record that the workflow owns the mount."""
        result = self._run(WorkflowStep(0, f"mount {source} at {target}", ("mount", source, target), target, False, "", ""))
        del result
        self._mounted.append((source, target))

    def _verify_mount(self, source: str, target: str) -> None:
        """Confirm the mount point is backed by the expected device."""
        result = self.runner.run(["findmnt", "-n", "-o", "SOURCE", "--target", target], timeout=MOUNT_TIMEOUT_SECONDS)
        actual = result.stdout.strip()
        if not result.ok or not actual:
            raise WorkflowFailure(
                self._recovery_report(None, f"findmnt could not resolve {target}"),
                last_success=self._last_success(),
                failed_argv=result.argv,
                exit_code=result.exit_code or 1,
                changed=[source],
            )
        if os.path.realpath(actual) != os.path.realpath(source):
            raise WorkflowFailure(
                self._recovery_report(None, f"{target} is backed by {actual}, expected {source}"),
                last_success=self._last_success(),
                failed_argv=result.argv,
                exit_code=1,
                changed=[source],
            )
        self._results.append(StepResult(len(self._results) + 1, f"verify mount {target}", result.argv, False, 0, detail=f"source={actual}"))

    def _install_grub(self, device: UsbDevice) -> None:
        """Install GRUB for BIOS and UEFI against the mounted root."""
        bios = ("grub-install", "--target=i386-pc", f"--boot-directory={self.mount_root}/boot", device.path)
        self._run(WorkflowStep(0, "grub-install (BIOS)", bios, device.path, False, "", ""))
        uefi = (
            "grub-install",
            "--target=x86_64-efi",
            f"--efi-directory={self.mount_root}/boot/efi",
            f"--boot-directory={self.mount_root}/boot",
            "--removable",
            "--no-nvram",
        )
        self._run(WorkflowStep(0, "grub-install (UEFI)", uefi, device.path, False, "", ""))

    def _verify_install(self, device: UsbDevice) -> None:
        """Verify the bootloader and menu landed on the media."""
        checks = [
            (f"{self.mount_root}/boot/grub/grub.cfg", "menu"),
            (f"{self.mount_root}/boot/grub/i386-pc", "BIOS modules"),
            (f"{self.mount_root}/boot/efi/EFI/BOOT/BOOTX64.EFI", "UEFI loader"),
        ]
        LOG.info("verifying usb artifacts", extra={"mount_root": self.mount_root})
        problems = [f"missing {label}: {path}" for path, label in checks if not Path(path).exists()]
        if problems:
            raise WorkflowFailure(
                self._recovery_report(None, "post-install verification failed: " + "; ".join(problems)),
                last_success=self._last_success(),
                failed_argv=(),
                exit_code=1,
                changed=[device.path],
            )
        self._results.append(StepResult(len(self._results) + 1, "verify bootloader and menu", (), False, 0, detail="BIOS and UEFI artifacts present"))

    def _run(self, step: WorkflowStep, *, stdin_text: str | None = None) -> CommandResult:
        """Execute a command step, recording the result."""
        LOG.info("usb step", extra={"step": step.description, "argv": list(step.argv), "destructive": step.destructive})
        result = self.runner.run(step.argv, timeout=GRUB_TIMEOUT_SECONDS, stdin_text=stdin_text)
        self._results.append(
            StepResult(len(self._results) + 1, step.description, result.argv, step.destructive, result.exit_code, detail=result.stderr.strip()[:200])
        )
        if not result.ok:
            raise WorkflowFailure(
                self._recovery_report(step, result.failure_reason()),
                last_success=self._last_success(),
                failed_argv=result.argv,
                exit_code=result.exit_code,
                changed=[step.target],
            )
        return result

    def _last_success(self) -> str:
        """Return the description of the last successful step."""
        successful = [result for result in self._results if result.ok]
        if not successful:
            return "none"
        return successful[-1].description

    def _safe_cleanup(self) -> None:
        """Unmount only mounts this workflow created, newest first."""
        while self._mounted:
            source, target = self._mounted.pop()
            result = self.runner.run(["umount", target], timeout=MOUNT_TIMEOUT_SECONDS)
            LOG.info("usb cleanup unmount", extra={"target": target, "source": source, "exit_code": result.exit_code})

    def _recovery_report(self, step: WorkflowStep | None, detail: str) -> str:
        """Return a report an operator can act on."""
        lines = [
            "USB provisioning stopped.",
            f"  device:        {self.selector}",
            f"  failed step:   {step.description if step else 'preflight verification'}",
            f"  detail:        {detail}",
            f"  last success:  {self._last_success()}",
            "  mutations:     the partition table and any formatted partitions may be modified",
            "  cleanup:       only mounts created by this workflow were unmounted",
            "  next:          inspect the device with 'ugrpc provision usb-inspect --device <node>'; no automatic repartitioning or repair is attempted",
        ]
        return "\n".join(lines)


def _is_root() -> bool:
    """Return whether the current process is privileged."""
    return os.geteuid() == 0


def read_partition_table(runner: CommandRunner, device: UsbDevice) -> list[UsbDevice]:
    """Return the current partitions of a device, freshly enumerated."""
    return find_device(read_devices(runner), device.name).partitions
