"""Automation API.

Every interface — CLI, Textual TUI and external programs — talks to these
services. The API wraps the provisioning control plane and never reimplements
media inspection, profile resolution, menu generation or deployment planning.
"""

from provisioning.api.application import ProvisioningApplication
from provisioning.api.media import MediaService
from provisioning.api.menus import MenuService
from provisioning.api.models import (
    BootloaderEntry,
    DashboardView,
    DeploymentPlanView,
    DiagnosticCheck,
    MediaView,
    OperationRecord,
    ProfileView,
    PxeConfigView,
    ServiceView,
    StepView,
    UsbDeviceView,
)
from provisioning.api.profiles import ProfileService
from provisioning.api.pxe import PxeService
from provisioning.api.usb import UsbService

__all__ = [
    "BootloaderEntry",
    "DashboardView",
    "DeploymentPlanView",
    "DiagnosticCheck",
    "MediaService",
    "MediaView",
    "MenuService",
    "OperationRecord",
    "ProfileService",
    "ProfileView",
    "ProvisioningApplication",
    "PxeConfigView",
    "PxeService",
    "ServiceView",
    "StepView",
    "UsbDeviceView",
    "UsbService",
]
