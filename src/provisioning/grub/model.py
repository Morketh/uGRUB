"""Target agnostic menu model.

The model is a pure description of what a menu should contain. Renderers turn it
into removable-media or network-boot configuration; nothing in this module knows
about paths, UUIDs or protocols.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from provisioning.media.detect import ClassificationRules
from provisioning.media.manifest import MediaRecord, TargetState
from provisioning.profiles.load import Profile, ProfileRegistry

NORMAL_LABEL = "Install normally"
AUTO_LABEL = "Install automatically (wipes disk)"
UNATTENDED_LABEL = "Unattended Collective Installer"

# Handlers whose kernel and initrd live in the ISO9660 tree and therefore can be
# loaded either from a loopback ISO or over the network.
MENU_CAPABLE_HANDLERS = frozenset({"debian_installer", "debian_live", "casper_live", "rhel_installer", "freebsd_installer", "proxmox_installer"})

DEFAULT_KERNELS = {
    "debian_installer": ("install.amd/vmlinuz", "install.amd/initrd.gz"),
    "debian_live": ("live/vmlinuz", "live/initrd.img"),
    "casper_live": ("casper/vmlinuz", "casper/initrd"),
    "rhel_installer": ("images/pxeboot/vmlinuz", "images/pxeboot/initrd.img"),
    "freebsd_installer": ("boot/kernel/kernel", "boot/mfsroot"),
    "proxmox_installer": ("boot/linux26", "boot/initrd.img"),
}


@dataclass(frozen=True)
class MenuEntry:
    """One bootable menu entry.

    Attributes:
        label: Entry label.
        kind: ``normal`` or ``unattended``.
        media_id: Media record the entry belongs to.
        profile_id: Profile id for unattended entries.
        kernel: In-image kernel path.
        initrd: In-image initrd path, empty when the distribution has none.
        args: Kernel arguments for this entry.
        group: Submenu the entry belongs to, empty when it sits directly in
            its distribution menu. Entries sharing a group are rendered as one
            submenu instead of a run of long labels.
        loader: Bootloader verb for a standalone tool image, ``chainload`` or
            ``linux16``. Empty for kernel/initrd entries.
        path: Tool image path relative to the served media prefix.
        firmware: Firmware the entry is valid on, ``bios`` or ``uefi``; empty
            means either. A UEFI application and a 32-bit BIOS image are not
            interchangeable, so a menu must not offer the other one.
    """

    label: str
    kind: str
    media_id: str
    profile_id: str | None
    kernel: str
    initrd: str
    args: tuple[str, ...] = ()
    group: str = ""
    loader: str = ""
    path: str = ""
    firmware: str = ""


@dataclass(frozen=True)
class ToolEntry:
    """One bootable image that is not a kernel and initrd pair.

    Attributes:
        label: Entry label.
        loader: Bootloader verb, ``chainloader`` for a standalone image or
            ``linux16`` for an image using the Linux 16-bit boot protocol.
        path: Image path relative to the served media prefix.
        firmware: Firmware the image boots on, ``bios`` or ``uefi``; empty means
            either.
    """

    label: str
    loader: str
    path: str
    firmware: str = ""


@dataclass(frozen=True)
class ToolNode:
    """A set of tool images shown as one distribution in a category.

    Attributes:
        label: Display label, for example ``MemTest86``.
        category: Category id the tool appears under.
        family: Family id inside that category.
        entries: Images offered for this tool.
    """

    label: str
    category: str
    family: str
    entries: tuple[ToolEntry, ...]


@dataclass
class DistroNode:
    """A distribution and its entries.

    Attributes:
        label: Display label including version, for example ``Debian 13.3.0``.
        media: Media records contributing entries.
        entries: Ordered menu entries.
    """

    label: str
    media: list[MediaRecord] = field(default_factory=list)
    entries: list[MenuEntry] = field(default_factory=list)


@dataclass
class FamilyNode:
    """An OS family inside a category."""

    family: str
    label: str
    distros: list[DistroNode] = field(default_factory=list)


@dataclass
class CategoryNode:
    """A top level menu category."""

    category: str
    label: str
    order: int
    families: list[FamilyNode] = field(default_factory=list)

    @property
    def entry_count(self) -> int:
        """Return the number of entries in this category."""
        return sum(len(distro.entries) for family in self.families for distro in family.distros)


@dataclass
class MenuModel:
    """Complete menu description for one target.

    Attributes:
        target: Deployment target the model was built for.
        categories: Ordered categories.
        suppressed: Media that could not contribute entries, with the reason.
    """

    target: str
    categories: list[CategoryNode] = field(default_factory=list)
    suppressed: list[tuple[str, str]] = field(default_factory=list)

    @property
    def entry_count(self) -> int:
        """Return the total number of entries in the model."""
        return sum(category.entry_count for category in self.categories)


def build_menu_model(
    records: list[MediaRecord],
    registry: ProfileRegistry,
    rules: ClassificationRules,
    target: str,
    *,
    include_unattended: bool = True,
    tools: Sequence[ToolNode] = (),
) -> MenuModel:
    """Build the logical menu for one deployment target.

    Args:
        records: Media records to consider.
        registry: Profile registry supplying unattended entries.
        rules: Classification rules supplying category and family labels.
        target: ``usb`` or ``pxe``.
        include_unattended: Whether unattended entries are generated.

    Returns:
        The menu model.

    Raises:
        ValueError: If the target is unknown.
    """
    if target not in {"usb", "pxe"}:
        raise ValueError(f"unknown deployment target: {target!r}")

    model = MenuModel(target=target)
    categories: dict[str, CategoryNode] = {}
    families: dict[tuple[str, str], FamilyNode] = {}
    distros: dict[tuple[str, str, str], DistroNode] = {}

    for record in sorted(records, key=lambda item: (item.category, item.family, item.name, item.media_id)):
        state = record.targets.get(target, TargetState())
        if not state.staged:
            model.suppressed.append((record.media_id, f"not staged for {target}"))
            continue
        if record.handler not in MENU_CAPABLE_HANDLERS:
            model.suppressed.append((record.media_id, f"handler {record.handler!r} has no menu-capable boot payload"))
            continue
        if target == "pxe" and not record.capabilities.pxe:
            model.suppressed.append((record.media_id, "media is not network boot capable"))
            continue
        if target == "usb" and not record.capabilities.usb:
            model.suppressed.append((record.media_id, "media is not removable-media deployable"))
            continue

        kernel, initrd = _payload_paths(record)
        if not kernel:
            model.suppressed.append((record.media_id, "no kernel payload available"))
            continue

        category_node = categories.setdefault(
            record.category,
            CategoryNode(category=record.category, label=rules.category_label(record.category), order=rules.category_order(record.category)),
        )
        family_node = families.get((record.category, record.family))
        if family_node is None:
            family_label = str(rules.families.get(record.family, {}).get("label", record.family.title()))
            family_node = FamilyNode(family=record.family, label=family_label)
            families[(record.category, record.family)] = family_node
            category_node.families.append(family_node)

        distro_key = (record.category, record.family, record.media_id)
        distro_node = distros.get(distro_key)
        if distro_node is None:
            distro_node = DistroNode(label=record.name)
            distros[distro_key] = distro_node
            family_node.distros.append(distro_node)
        distro_node.media.append(record)

        distro_node.entries.append(
            MenuEntry(
                # An automated image wipes a disk without asking again: say so on the menu.
                label=AUTO_LABEL if record.auto_install else NORMAL_LABEL,
                kind="normal",
                media_id=record.media_id,
                profile_id=None,
                kernel=kernel,
                initrd=initrd,
                args=_normal_args(record, target),
            )
        )

        if include_unattended and record.capabilities.unattended and record.family == "debian":
            for profile in _applicable_profiles(record, registry):
                distro_node.entries.append(
                    MenuEntry(
                        label=profile.label,
                        kind="unattended",
                        media_id=record.media_id,
                        profile_id=profile.id,
                        kernel=kernel,
                        initrd=initrd,
                        args=_unattended_args(record, profile, target),
                        group=UNATTENDED_LABEL,
                    )
                )

    for tool in tools:
        if not tool.entries:
            continue
        category_node = categories.setdefault(
            tool.category,
            CategoryNode(category=tool.category, label=rules.category_label(tool.category), order=rules.category_order(tool.category)),
        )
        family_node = families.get((tool.category, tool.family))
        if family_node is None:
            family_label = str(rules.families.get(tool.family, {}).get("label", tool.family.title()))
            family_node = FamilyNode(family=tool.family, label=family_label)
            families[(tool.category, tool.family)] = family_node
            category_node.families.append(family_node)
        distro_node = DistroNode(label=tool.label)
        family_node.distros.append(distro_node)
        for item in tool.entries:
            distro_node.entries.append(
                MenuEntry(
                    label=item.label,
                    kind="tool",
                    media_id="",
                    profile_id=None,
                    kernel="",
                    initrd="",
                    loader=item.loader,
                    path=item.path,
                    firmware=item.firmware,
                )
            )

    model.categories = sorted(categories.values(), key=lambda node: (node.order, node.category))
    for category in model.categories:
        category.families.sort(key=lambda node: node.label.lower())
        for family in category.families:
            family.distros.sort(key=lambda node: node.label.lower())
    return model


def _payload_paths(record: MediaRecord) -> tuple[str, str]:
    """Return the in-image kernel and initrd paths for a record.

    Removable media loads these from inside the loopback ISO, so the full
    in-image path is required; network renderers reduce it to the file name of
    the extracted payload.
    """
    kernel = record.payload_sources.get("kernel", "")
    initrd = record.payload_sources.get("initrd", "")
    if kernel:
        return kernel, initrd
    default_kernel, default_initrd = DEFAULT_KERNELS.get(record.handler, ("", ""))
    return default_kernel, default_initrd


def _applicable_profiles(record: MediaRecord, registry: ProfileRegistry) -> list[Profile]:
    """Return profiles declared for the record, validated against the registry."""
    profiles: list[Profile] = []
    for profile_id in record.profiles:
        try:
            profile = registry.get(profile_id)
        except Exception:
            continue
        if profile.family == record.family:
            profiles.append(profile)
    if profiles:
        return profiles
    return registry.for_family(record.family)


def _normal_args(record: MediaRecord, target: str) -> tuple[str, ...]:
    """Return kernel arguments for a normal install entry."""
    if record.handler == "debian_installer":
        # {payload:root} becomes fetch=<served ISO> on PXE when the repository is
        # served, which gives the installer a media source; otherwise d-i has
        # neither a CD nor a source and stops at "cannot find the installation
        # media" before it can apply the preseed.
        return ("priority=critical", "{payload:root}", "{debug:log}", "{debug:serial}")
    if record.handler in {"debian_live", "casper_live"}:
        return ("boot=live", "components", "quiet", "splash", "noeject", "{payload:root}")
    if record.handler == "freebsd_installer":
        return ("-D",)
    if record.handler == "proxmox_installer":
        # Proxmox picks its installer mode from this command line: the vendor entry for
        # "Install Proxmox VE (Automated)" carries proxmox-start-auto-installer, the
        # interactive ones do not. Passing it to an image with no mode file drops the
        # installer to a debug shell, so it is only added for a prepared image.
        args = ["ro", "ramdisk_size=16777216", "rw"]
        if record.auto_install:
            args.append("proxmox-start-auto-installer")
        return tuple(args)
    return ()


def _unattended_args(record: MediaRecord, profile: Profile, target: str) -> tuple[str, ...]:
    """Return kernel arguments for an unattended entry."""
    base = ["auto=true", "priority=critical"]
    if record.handler == "debian_installer":
        base.append("interface=auto")
        base.append("{payload:root}")
        base.append("{debug:log}")
        base.append("{debug:serial}")
    target_hint = "preseed/url=" if target == "pxe" else "preseed/file="
    base.append(f"{target_hint}{{preseed:{profile.id}}}")
    return tuple(base)
