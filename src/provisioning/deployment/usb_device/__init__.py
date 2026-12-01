"""Physical USB provisioning: discovery, safety gates and controlled execution.

This package is the only implementation of USB hardware provisioning. The
shared control plane owns media, menus and profiles; this layer owns the
destructive device workflow and nothing else.
"""

from provisioning.deployment.usb_device.discover import SystemProbe, discover_devices, inspect_device, parse_lsblk
from provisioning.deployment.usb_device.layout import PARTITIONS, PartitionSpec, partition_paths
from provisioning.deployment.usb_device.model import DeviceIdentity, StepResult, UsbDevice
from provisioning.deployment.usb_device.runner import CommandResult, CommandRunner, SubprocessRunner
from provisioning.deployment.usb_device.safety import SafetyReport, check_device
from provisioning.deployment.usb_device.workflow import UsbWorkflow, WorkflowFailure, WorkflowPlan

__all__ = [
    "PARTITIONS",
    "CommandResult",
    "CommandRunner",
    "DeviceIdentity",
    "PartitionSpec",
    "SafetyReport",
    "StepResult",
    "SubprocessRunner",
    "SystemProbe",
    "UsbDevice",
    "UsbWorkflow",
    "WorkflowFailure",
    "WorkflowPlan",
    "check_device",
    "discover_devices",
    "inspect_device",
    "parse_lsblk",
    "partition_paths",
]
