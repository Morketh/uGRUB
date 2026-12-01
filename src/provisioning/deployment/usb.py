"""Removable media deployment backend.

Partition layout, filesystem labels and GRUB installation commands are the
product specification that USB media has always used. Formatting is never
performed by this module: the plan contains the commands, and a human runs them
deliberately, or hands them to the device workflow in
:mod:`provisioning.deployment.usb_device`.
"""

from __future__ import annotations

from pathlib import Path

from provisioning.deployment.base import Artifact, DeploymentPlan, DeploymentTarget
from provisioning.deployment.usb_device.layout import PARTITIONS, PartitionSpec, fdisk_script
from provisioning.errors import ValidationError
from provisioning.grub.generate import GrubOptions, render_removable_config
from provisioning.grub.model import MenuModel
from provisioning.preseed.compose import PreseedDocument

EFI_LABEL = "EFI"
SHARED_LABEL = "SHARED"
MULTIBOOT_LABEL = "MULTIBOOT"
USB_MEDIA_PREFIX = "images"

__all__ = ["PARTITIONS", "PartitionSpec", "UsbBackend"]


class UsbBackend(DeploymentTarget):
    """Removable media backend."""

    target = "usb"

    def plan(  # type: ignore[override]
        self,
        model: MenuModel,
        options: GrubOptions,
        *,
        device: str = "",
        theme_source: Path | None = None,
        preseed_documents: dict[str, PreseedDocument] | None = None,
        media_root: Path | None = None,
    ) -> DeploymentPlan:
        """Build a removable media plan.

        Args:
            model: Menu model for the ``usb`` target.
            options: Renderer options.
            device: Target block device, for example ``/dev/sdX``. Required for
                host actions, not for artifact generation.
            theme_source: Directory holding the uGRUB themes.
            preseed_documents: Composed preseed documents keyed by profile id.
            media_root: Workspace ``media`` directory used to resolve staged ISOs.

        Returns:
            The deployment plan.

        Raises:
            ValidationError: If the model target is wrong.
        """
        if model.target != "usb":
            raise ValidationError(f"usb backend received a {model.target!r} menu model")

        plan = DeploymentPlan(target=self.target)
        plan.warnings.append("USB partitioning and formatting are never automated; run the printed commands manually.")

        bios = render_removable_config(model, options, "bios")
        uefi = render_removable_config(model, options, "uefi")
        for firmware, rendered in (("bios", bios), ("uefi", uefi)):
            plan.problems.extend(f"{firmware}: {problem}" for problem in rendered.problems)
            plan.artifacts.append(
                Artifact(
                    relative_path=f"generated/usb/{firmware}/grub.cfg",
                    content=rendered.text,
                    description=f"removable media GRUB config ({firmware})",
                )
            )

        plan.artifacts.append(Artifact(relative_path="boot/grub/grub.cfg", content=uefi.text, description="GRUB config installed at /boot/grub/grub.cfg"))
        for relative, content in sorted(uefi.files.items()):
            plan.artifacts.append(
                Artifact(
                    relative_path=f"boot/grub/{relative}",
                    content=content,
                    description="GRUB menu level",
                )
            )

        if theme_source is not None:
            theme_dir = Path(theme_source) / options.theme
            if not theme_dir.is_dir():
                plan.problems.append(f"theme directory not found: {theme_dir}")
            else:
                for path in sorted(theme_dir.rglob("*")):
                    if path.is_file():
                        plan.artifacts.append(
                            Artifact(
                                relative_path=f"boot/grub/themes/{options.theme}/{path.relative_to(theme_dir).as_posix()}",
                                source=path,
                                description="theme asset",
                            )
                        )
        else:
            plan.warnings.append("no theme source supplied; the menu falls back to text mode")

        for profile_id, document in sorted((preseed_documents or {}).items()):
            plan.artifacts.append(
                Artifact(
                    relative_path=f"boot/grub/preseed/{profile_id}.cfg",
                    content=document.render(profile_id=profile_id),
                    description=f"preseed for profile {profile_id}",
                )
            )

        plan.artifacts.extend(_mirror_media(model, media_root))
        plan.host_actions = _host_actions(device)
        if not device:
            plan.warnings.append("no --device supplied: partitioning commands omitted from the plan")
        return plan


def _mirror_media(model: MenuModel, media_root: Path | None) -> list[Artifact]:
    """Return artifacts that copy staged ISO images onto the USB tree."""
    artifacts: list[Artifact] = []
    if media_root is None:
        return artifacts
    for category in model.categories:
        for family in category.families:
            for distro in family.distros:
                for record in distro.media:
                    state = record.targets.get("usb")
                    if state is None or not state.path:
                        continue
                    source = Path(media_root) / "usb" / record.category / record.family / record.media_id / record.iso_filename
                    relative = f"{state.path}/{record.iso_filename}"
                    artifacts.append(Artifact(relative_path=relative, source=source, description=f"ISO for {record.name}", mode=0o444))
    return artifacts


def _host_actions(device: str) -> list[str]:
    """Return the privileged commands for creating the USB drive."""
    if not device:
        return []
    suffix = "p" if "nvme" in device else ""
    efi = f"{device}{suffix}1"
    shared = f"{device}{suffix}2"
    root = f"{device}{suffix}3"
    script = fdisk_script()
    return [
        f"printf '{script}' | sudo fdisk {device}",
        f"sudo partprobe {device}",
        f"sudo mkfs.vfat -F 32 -n {EFI_LABEL} {efi}",
        f"sudo mkfs.ext4 -F -L {SHARED_LABEL} {shared}",
        f"sudo mkfs.ext4 -F -L {MULTIBOOT_LABEL} {root}",
        f"sudo mkdir -p /mnt/boot/efi && sudo mount {root} /mnt && sudo mount {efi} /mnt/boot/efi",
        f"sudo grub-install --target=i386-pc --boot-directory=/mnt/boot {device}",
        "sudo grub-install --target=x86_64-efi --efi-directory=/mnt/boot/efi --boot-directory=/mnt/boot --removable --no-nvram",
        "sudo umount /mnt/boot/efi /mnt",
    ]
