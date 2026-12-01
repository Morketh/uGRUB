"""USB service: discovery, planning and gated execution."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from provisioning.api.application import ProvisioningApplication
from provisioning.api.media import MediaService
from provisioning.api.menus import MenuService, grub_options
from provisioning.api.models import DeploymentPlanView, PartitionView, StepView, UsbDeviceView
from provisioning.deployment.base import DeploymentTarget
from provisioning.deployment.usb import UsbBackend
from provisioning.deployment.usb_device import SubprocessRunner, SystemProbe, UsbDevice, UsbWorkflow, check_device, discover_devices
from provisioning.deployment.usb_device.discover import find_device
from provisioning.deployment.usb_device.workflow import WorkflowFailure
from provisioning.errors import ProvisioningError
from provisioning.grub.generate import GrubOptions

StepListener = Callable[[str], None]


def device_view(device: UsbDevice, *, eligible: bool, blocked_by: tuple[str, ...]) -> UsbDeviceView:
    """Convert a device to an API view.

    Args:
        device: Discovered device.
        eligible: Whether safety gates passed.
        blocked_by: Safety refusals.

    Returns:
        The device view.
    """
    return UsbDeviceView(
        path=device.path,
        name=device.name,
        sysfs=device.sysfs_path,
        major_minor=device.major_minor,
        size_bytes=device.size_bytes,
        model=device.model,
        vendor=device.vendor,
        serial=device.serial,
        wwn=device.wwn,
        transport=device.transport,
        removable=device.removable,
        read_only=device.read_only,
        partition_table=device.partition_table,
        partitions=tuple(
            PartitionView(
                path=child.path,
                size_bytes=child.size_bytes,
                filesystem=child.filesystem,
                label=child.label,
                uuid=child.uuid,
                mountpoints=tuple(child.mountpoints),
                kind=child.type,
            )
            for child in device.descendants()
        ),
        eligible=eligible,
        blocked_by=blocked_by,
        token=device.confirmation_token(),
    )


class UsbService:
    """USB operations shared by the CLI, TUI and automation."""

    def __init__(
        self,
        application: ProvisioningApplication,
        *,
        runner=None,  # noqa: ANN001
        probe=None,  # noqa: ANN001
        mount_root: str | None = None,
        allow_non_removable: bool = False,
    ) -> None:
        """Bind the service.

        Args:
            application: Shared application service.
            runner: Optional command runner, injectable for tests.
            probe: Optional system probe, injectable for tests.
            mount_root: Mount root override.
            allow_non_removable: Permit a fixed disk that passes every other check.
        """
        self.app = application
        self.menus = MenuService(application)
        self.media = MediaService(application)
        self.runner = runner or SubprocessRunner()
        self.probe = probe or SystemProbe()
        self.mount_root = mount_root or application.settings.mount_root
        self.allow_non_removable = allow_non_removable

    def discover(self) -> tuple[list[UsbDeviceView], str]:
        """Return every whole disk with its safety status.

        Returns:
            Device views and an error string, empty when discovery succeeded.
        """
        try:
            devices = discover_devices(self.runner, self.probe)
        except (ProvisioningError, OSError) as exc:
            return [], str(exc)
        views: list[UsbDeviceView] = []
        for device in devices:
            report = check_device(device, devices, self.probe)
            views.append(device_view(device, eligible=report.eligible, blocked_by=tuple(report.problems)))
        views.sort(key=lambda view: view.path)
        return views, ""

    def inspect(self, selector: str) -> UsbDeviceView:
        """Return one device view with a fresh safety report."""
        devices = discover_devices(self.runner, self.probe)
        device = find_device(devices, selector)
        report = check_device(device, devices, self.probe)
        return device_view(device, eligible=report.eligible, blocked_by=tuple(report.problems))

    def workflow(self, selector: str, options: GrubOptions) -> UsbWorkflow:
        """Build a workflow whose staging callback uses the shared menu service."""
        return UsbWorkflow(
            selector,
            mount_root=self.mount_root,
            runner=self.runner,
            probe=self.probe,
            allow_non_removable=self.allow_non_removable,
            stage_callback=self._stage_callback(options),
        )

    def plan(self, selector: str, options: GrubOptions | None = None) -> DeploymentPlanView:
        """Return the destructive plan for a device."""
        options = options or grub_options(self.app)
        workflow = self.workflow(selector, options)
        plan = workflow.plan()
        return DeploymentPlanView(
            target="usb",
            device=plan.device.path,
            mount_root=plan.mount_root,
            token=plan.token,
            steps=tuple(
                StepView(
                    index=step.index,
                    description=step.description,
                    argv=step.argv,
                    target=step.target,
                    destructive=step.destructive,
                    verify=step.verify,
                )
                for step in plan.steps
            ),
            warnings=tuple(plan.warnings),
            problems=tuple(plan.safety.problems),
            storage_bytes=self.media.storage_requirement(("usb",)),
        )

    def authorize(self, selector: str, token: str) -> None:
        """Validate a confirmation token without executing anything.

        Raises:
            AuthorizationError: If the token is missing or does not match.
        """
        workflow = self.workflow(selector, grub_options(self.app))
        workflow.authorize(token)

    def execute(self, selector: str, token: str, options: GrubOptions | None = None, on_step: StepListener | None = None) -> dict[str, object]:
        """Authorize and execute the workflow, recording history.

        Args:
            selector: Device node or name.
            token: Confirmation token from the plan.
            options: Renderer options.
            on_step: Optional callback invoked with each step description.

        Returns:
            A dictionary with ``steps``, ``operation`` and ``device``.

        Raises:
            AuthorizationError: If authorization fails.
            WorkflowFailure: If a step fails; the report is attached.
        """
        options = options or grub_options(self.app)
        workflow = self.workflow(selector, options)
        plan = workflow.plan()
        authorization = workflow.authorize(token)
        record = self.app.history.start(
            "usb.execute",
            target="usb",
            summary=f"prepare USB media on {plan.device.path}",
            device=plan.device.path,
        )
        try:
            results = workflow.execute(authorization)
        except WorkflowFailure as exc:
            self.app.history.finish(
                record,
                status="failed",
                steps=tuple(result.description for result in getattr(exc, "results", []) or []),
                problems=(exc.report,),
                summary=f"USB provisioning failed on {plan.device.path}",
            )
            raise
        steps = tuple(result.description for result in results)
        self.app.history.finish(record, status="ok", steps=steps, summary=f"USB media prepared on {plan.device.path}")
        if on_step is not None:
            for description in steps:
                on_step(description)
        return {"steps": steps, "device": plan.device.path, "operation": record.operation_id}

    def _stage_callback(self, options: GrubOptions):  # noqa: ANN202
        """Return a callback that stages media and menus into a mounted root."""

        def stage(mount_root: Path, uuid: str) -> list[Path]:
            staged_options = self.menus.options_with_uuid(options, uuid)
            plan = self.menus.plan("usb", staged_options)
            problems = plan.validate()
            if problems:
                raise ProvisioningError("USB staging plan is invalid: " + "; ".join(problems))
            backend: DeploymentTarget = UsbBackend()
            return backend.apply(plan, mount_root)

        return stage
