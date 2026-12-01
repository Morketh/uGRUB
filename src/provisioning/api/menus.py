"""Menu and plan service: the single producer of GRUB output and plans."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from provisioning.api.application import ProvisioningApplication
from provisioning.api.models import DeploymentPlanView, StepView
from provisioning.api.profiles import ProfileService
from provisioning.deployment.base import DeploymentPlan
from provisioning.deployment.pxe import NetworkOptions, PxeBackend
from provisioning.deployment.usb import UsbBackend
from provisioning.errors import ValidationError
from provisioning.grub.generate import GrubOptions, render_network_config, render_removable_config
from provisioning.grub.model import MenuModel, build_menu_model

TARGETS = ("usb", "pxe")
FIRMWARES = ("bios", "uefi")


def grub_options(
    app: ProvisioningApplication,
    *,
    uuid: str = "",
    theme: str | None = None,
    timeout: int | None = None,
    label: str | None = None,
    http_base: str | None = None,
    tftp_server: str | None = None,
) -> GrubOptions:
    """Build renderer options from configuration with explicit overrides.

    Args:
        app: Application service supplying ``config/pxe.toml``.
        uuid: Filesystem UUID for removable media.
        theme: Theme directory override.
        timeout: Menu timeout override.
        label: Filesystem label override.
        http_base: HTTP origin override.
        tftp_server: TFTP address override.

    Returns:
        Renderer options.
    """
    settings = app.settings
    return GrubOptions(
        theme=theme or settings.theme,
        timeout=timeout if timeout is not None else settings.timeout,
        uuid=uuid,
        label=label or settings.label,
        http_base=http_base or settings.http_base,
        tftp_server=tftp_server or settings.tftp_server,
        media_prefix=settings.media_prefix,
        preseed_prefix=settings.preseed_prefix,
    )


def network_options(app: ProvisioningApplication, options: GrubOptions) -> NetworkOptions:
    """Return proxy-DHCP parameters derived from configuration and options."""
    settings = app.settings
    return NetworkOptions(
        interface=settings.interface,
        network=settings.network,
        netmask=settings.netmask,
        http_base=options.http_base,
        tftp_server=options.tftp_server,
    )


class MenuService:
    """Menu generation, previews and deployment plans."""

    def __init__(self, application: ProvisioningApplication) -> None:
        """Bind the service to an application.

        Args:
            application: Shared application service.
        """
        self.app = application
        self.profiles = ProfileService(application)

    def model(self, target: str) -> MenuModel:
        """Build the shared menu model for a target."""
        if target not in TARGETS:
            raise ValidationError(f"unknown deployment target: {target}")
        records = list(self.app.manifest.records.values())
        return build_menu_model(records, self.app.registry, self.app.rules, target)

    def preview(self, target: str, firmware: str, options: GrubOptions) -> str:
        """Render a menu for preview without writing anything.

        Args:
            target: ``usb`` or ``pxe``.
            firmware: ``bios`` or ``uefi``.
            options: Renderer options.

        Returns:
            Rendered configuration text.

        Raises:
            ValidationError: If rendering produced target-inconsistent output.
        """
        model = self.model(target)
        if target == "usb":
            rendered = render_removable_config(model, options, firmware)
        else:
            rendered = render_network_config(model, options, firmware)
        if rendered.problems:
            raise ValidationError(f"{target}/{firmware} menu failed validation", rendered.problems)
        return rendered.text

    def plan(self, target: str, options: GrubOptions, *, device: str = "", firmware: str | None = None) -> DeploymentPlan:
        """Build a deployment plan for one target."""
        model = self.model(target)
        documents = self.profiles.documents()
        if target == "usb":
            plan = UsbBackend().plan(
                model,
                options,
                theme_source=self.app.themes_dir,
                preseed_documents=documents,
                media_root=self.app.workspace.media_root,
                device=device,
            )
        else:
            plan = PxeBackend().plan(
                model,
                options,
                network=network_options(self.app, options),
                preseed_documents=documents,
                http_root=self.app.workspace.root,
            )
        if firmware is not None:
            plan.artifacts = [item for item in plan.artifacts if f"/{firmware}/" in item.relative_path]
        return plan

    def view(self, target: str, options: GrubOptions, *, device: str = "") -> DeploymentPlanView:
        """Build a plan and convert it to an API view."""
        plan = self.plan(target, options, device=device)
        steps = tuple(
            StepView(
                index=step.index,
                description=step.description,
                argv=step.argv,
                target=step.target,
                destructive=step.destructive,
                verify=step.verify,
            )
            for step in getattr(plan, "steps", [])
        )
        telemetry = getattr(plan, "telemetry", None)
        if telemetry is None:
            telemetry = self._telemetry(target, device, options)
        return DeploymentPlanView(
            target=target,
            device=device,
            mount_root=str(getattr(plan, "mount_root", "")),
            token=str(getattr(plan, "token", "")),
            steps=steps,
            artifacts=tuple(artifact.relative_path for artifact in plan.artifacts),
            warnings=tuple(plan.warnings),
            problems=tuple(plan.validate()),
            storage_bytes=telemetry["storage_bytes"],
            http_base=telemetry["http_base"],
        )

    def write(self, targets: tuple[str, ...], options: GrubOptions, *, dry_run: bool = False) -> list[Path]:
        """Write generated menus and preseed files for the given targets.

        Args:
            targets: Targets to regenerate.
            options: Renderer options.
            dry_run: Report destinations without writing.

        Returns:
            Paths written, or would-be paths for a dry run.
        """
        written: list[Path] = []
        for target in targets:
            plan = self.plan(target, options)
            problems = plan.validate()
            if problems:
                raise ValidationError(f"{target} deployment plan is invalid", problems)
            for artifact in plan.artifacts:
                if artifact.content is None:
                    continue
                destination = self._destination(target, artifact.relative_path)
                if destination is None:
                    continue
                if dry_run:
                    written.append(destination)
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(artifact.content, encoding="utf-8")
                destination.chmod(artifact.mode)
                written.append(destination)
        return written

    def validate(self, targets: tuple[str, ...], options: GrubOptions) -> list[str]:
        """Validate manifests, profiles and generated plans."""
        problems = list(self.profiles.validate())
        for target in targets:
            plan = self.plan(target, options)
            problems.extend(f"{target}: {problem}" for problem in plan.validate())
        return problems

    def _destination(self, target: str, relative_path: str) -> Path | None:
        """Map a plan artifact to a workspace path."""
        if not relative_path.startswith(("generated/", "preseed/")):
            return None
        return self.app.workspace.root / relative_path

    def _telemetry(self, target: str, device: str, options: GrubOptions) -> dict[str, Any]:
        """Return storage and endpoint information for a plan view."""
        storage = 0
        for record in self.app.manifest.records.values():
            state = record.targets.get(target)
            if state is not None and state.staged:
                storage += record.iso_size
        return {"storage_bytes": storage, "http_base": options.http_base if target == "pxe" else ""}

    def options_with_uuid(self, options: GrubOptions, uuid: str) -> GrubOptions:
        """Return options carrying a verified filesystem UUID."""
        return replace(options, uuid=uuid)
