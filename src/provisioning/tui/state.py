"""UI state shared by the Textual workspaces.

This module holds no business logic: it keeps the services, the current
selection and the interaction mode so screens can stay small.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from provisioning.api.application import ProvisioningApplication
from provisioning.api.media import MediaService
from provisioning.api.menus import MenuService
from provisioning.api.profiles import ProfileService
from provisioning.api.pxe import PxeService
from provisioning.api.usb import UsbService


class Workspace(StrEnum):
    """Navigable workspaces."""

    DASHBOARD = "dashboard"
    MEDIA = "media"
    PROFILES = "profiles"
    USB = "usb"
    PXE = "pxe"
    HISTORY = "history"
    SETTINGS = "settings"


WORKSPACE_LABELS: dict[str, str] = {
    Workspace.DASHBOARD: "Dashboard",
    Workspace.MEDIA: "Media Library",
    Workspace.PROFILES: "Profiles",
    Workspace.USB: "USB Provisioning",
    Workspace.PXE: "PXE Provisioning",
    Workspace.HISTORY: "Operation History",
    Workspace.SETTINGS: "Settings",
}


@dataclass
class UiState:
    """Services and selection state for one application instance.

    Attributes:
        application: Shared application service.
        media: Media service.
        profiles: Profile service.
        menus: Menu service.
        usb: USB service.
        pxe: PXE service.
        workspace: Active workspace.
        selected_media: Currently selected media id.
        selected_profile: Currently selected profile id.
        selected_device: Currently selected USB device path.
        target: Last deployment target chosen for shared plans.
        busy: Whether a long operation is running.
        log_lines: Recent structured log lines mirrored into the UI.
    """

    application: ProvisioningApplication
    media: MediaService
    profiles: ProfileService
    menus: MenuService
    usb: UsbService
    pxe: PxeService
    workspace: str = Workspace.DASHBOARD
    selected_media: str = ""
    selected_profile: str = ""
    selected_device: str = ""
    target: str = "usb"
    busy: bool = False
    log_lines: list[str] = field(default_factory=list)

    @classmethod
    def create(cls, application: ProvisioningApplication, *, mount_root: str | None = None, runner=None, probe=None) -> UiState:  # noqa: ANN001
        """Build the default service graph.

        Args:
            application: Shared application service.
            mount_root: USB mount root override.
            runner: Optional command runner for USB discovery in tests.
            probe: Optional system probe for USB discovery in tests.

        Returns:
            Populated UI state.
        """
        return cls(
            application=application,
            media=MediaService(application),
            profiles=ProfileService(application),
            menus=MenuService(application),
            usb=UsbService(application, runner=runner, probe=probe, mount_root=mount_root),
            pxe=PxeService(application),
        )
