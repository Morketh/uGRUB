"""Distribution classification and boot capability detection.

Classification is evidence driven and ordered: explicit overrides first, then
distribution rules from ``config/families.toml``, then metadata files inside the
image. Unclassifiable media is reported as ``unknown`` rather than guessed, so a
misclassification is always visible in the manifest.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from provisioning.errors import ClassificationError
from provisioning.media.inspect import IsoImage

ARCH_PATTERNS = (
    ("amd64", re.compile(r"(amd64|x86_64|x86-64)")),
    ("arm64", re.compile(r"(arm64|aarch64)")),
    ("i386", re.compile(r"(i386|i686|x86)(?![_-]?64)")),
)

VERSION_PATTERNS = (
    re.compile(r"(\d{4}\.\d+(?:\.\d+)?)"),  # kali 2025.2
    re.compile(r"(\d+\.\d+\.\d+)"),  # 13.3.0
    re.compile(r"(\d+\.\d+)"),  # 9.5
    re.compile(r"(?:win(?:dows)?[ _-]?)(\d+)(?!\.)"),  # windows 11
)

# Layout adapters. Each handler knows how to reach the kernel and initrd that a
# given distribution family keeps inside its ISO9660 tree.
HANDLERS: dict[str, dict[str, Any]] = {
    "debian_installer": {
        "label": "Debian installer (netinst)",
        "kernel_glob": "install.*/vmlinuz",
        "initrd_glob": "install.*/initrd.gz",
        "pxe": True,
    },
    "debian_live": {
        "label": "Debian live",
        "kernel_glob": "live/vmlinuz*",
        "initrd_glob": "live/initrd*",
        "pxe": True,
    },
    "casper_live": {
        "label": "Ubuntu casper live",
        "kernel_glob": "casper/vmlinuz*",
        "initrd_glob": "casper/initrd*",
        "pxe": True,
    },
    "rhel_installer": {
        "label": "RHEL installer",
        "kernel_glob": "images/pxeboot/vmlinuz",
        "initrd_glob": "images/pxeboot/initrd.img",
        "pxe": True,
    },
    "freebsd_installer": {
        "label": "FreeBSD installer",
        "kernel_glob": "boot/kernel/kernel",
        "initrd_glob": "boot/mfsroot*",
        "pxe": True,
    },
    "proxmox_installer": {
        "label": "Proxmox VE installer",
        "kernel_glob": "boot/linux26",
        "initrd_glob": "boot/initrd.img",
        # The initrd only finds its media on a block device or at this path
        # inside the initrd itself, so a network boot has to carry the ISO.
        "initrd_iso": "/proxmox.iso",
        # The ISO ships the amd64 installer only; its i386 debs are extras,
        # and a bare file-tree scan would otherwise report i386.
        "arch": "amd64",
        "pxe": True,
    },
    "windows_setup": {
        "label": "Windows setup",
        "kernel_glob": "sources/boot.wim",
        "initrd_glob": "bootmgr*",
        "pxe": False,
    },
    "eltorito_only": {
        "label": "El Torito boot image only",
        "kernel_glob": "",
        "initrd_glob": "",
        "pxe": False,
    },
}


@dataclass(frozen=True)
class ClassificationRules:
    """Parsed classification rules from ``config/families.toml``.

    Attributes:
        categories: Mapping of category id to display label and order.
        families: Mapping of family id to rule table.
        distros: Mapping of distro id to rule table.
    """

    categories: dict[str, dict[str, Any]]
    families: dict[str, dict[str, Any]]
    distros: dict[str, dict[str, Any]]
    _volume_cache: dict[str, list[re.Pattern[str]]] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def load(cls, config_dir: Path) -> ClassificationRules:
        """Load rules from a configuration directory.

        Args:
            config_dir: Directory holding ``families.toml`` and ``media-categories.toml``.

        Returns:
            Parsed rules.

        Raises:
            ClassificationError: If a configuration file is missing or malformed.
        """
        families_path = config_dir / "families.toml"
        categories_path = config_dir / "media-categories.toml"
        for path in (families_path, categories_path):
            if not path.is_file():
                raise ClassificationError(f"classification config missing: {path}")
        try:
            family_data = tomllib.loads(families_path.read_text(encoding="utf-8"))
            category_data = tomllib.loads(categories_path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ClassificationError(f"invalid classification config: {exc}") from exc
        return cls(
            categories=category_data.get("categories", {}),
            families=family_data.get("families", {}),
            distros=family_data.get("distros", {}),
        )

    def category_label(self, category: str) -> str:
        """Return the display label for a category id."""
        return str(self.categories.get(category, {}).get("label", category.title()))

    def category_order(self, category: str) -> int:
        """Return the sort order for a category id."""
        return int(str(self.categories.get(category, {}).get("order", 999)))


@dataclass(frozen=True)
class MediaMetadata:
    """Classification result for one media item.

    Attributes:
        distro: Distribution slug, for example ``debian``.
        family: OS family slug, for example ``debian``.
        category: Menu category slug.
        label: Human readable distribution label.
        version: Detected version string.
        arch: Detected architecture.
        handler: Layout adapter name.
        bios: Whether the image can boot on legacy BIOS.
        uefi: Whether the image can boot on UEFI.
        usb: Whether the image can be deployed to USB.
        pxe: Whether the image can be deployed to PXE.
        unattended: Whether an unattended profile can be applied.
        auto_install: Whether the image carries an automated-install configuration
            (Proxmox auto-installer mode file).
        edition: Product edition slug from the matched rule, empty when the
            distribution has no edition distinction.
        notes: Detection evidence and caveats.
    """

    distro: str
    family: str
    category: str
    label: str
    version: str
    arch: str
    handler: str
    bios: bool
    uefi: bool
    usb: bool
    pxe: bool
    unattended: bool
    auto_install: bool = False
    edition: str = ""
    notes: tuple[str, ...] = ()

    def describe(self) -> str:
        """Return a one line human readable summary."""
        name = f"{self.label} {self.version}".strip()
        if self.edition:
            name = f"{name} {self.edition.title()}"
        firmware = "+".join(label for label, ok in (("bios", self.bios), ("uefi", self.uefi)) if ok) or "no-firmware"
        suffix = " automated" if self.auto_install else ""
        return f"{name} ({self.arch}) [{self.family}/{self.category}] {self.handler} {firmware}{suffix}"


def classify(
    image: IsoImage,
    rules: ClassificationRules,
    *,
    distro: str | None = None,
    family: str | None = None,
    category: str | None = None,
    unattended_profiles: tuple[str, ...] = (),
) -> MediaMetadata:
    """Classify an inspected image.

    Args:
        image: Inspected ISO image.
        rules: Loaded classification rules.
        distro: Explicit distribution override.
        family: Explicit family override.
        category: Explicit category override.
        unattended_profiles: Profile ids available for the media family.

    Returns:
        The classification result.

    Raises:
        ClassificationError: If overrides name unknown families or categories.
    """
    notes: list[str] = []
    matched = _match_distro(image, rules)
    if distro:
        if distro not in rules.distros:
            raise ClassificationError(f"unknown distribution override: {distro}")
        matched = rules.distros[distro]
        notes.append(f"distro overridden to {distro}")

    if matched is None:
        notes.append("no distribution rule matched")
        resolved_family = family or "unknown"
        resolved_distro = distro or "unknown"
        label = resolved_distro.title()
        resolved_category = category or "production"
    else:
        resolved_family = family or str(matched.get("family", "unknown"))
        resolved_distro = distro or _key_of(rules.distros, matched)
        label = str(matched.get("label", resolved_distro.title()))
        resolved_category = category or str(matched.get("category", "production"))

    if family and family not in rules.families:
        raise ClassificationError(f"unknown family override: {family}")
    if category and category not in rules.categories:
        raise ClassificationError(f"unknown category override: {category}")
    if resolved_family == "unknown" and not family:
        notes.append("family unknown; supply --family to classify explicitly")

    handler = _select_handler(image)
    handler_spec = HANDLERS[handler]
    kernel = _find(image, str(handler_spec["kernel_glob"]))
    initrd = _find(image, str(handler_spec["initrd_glob"]))
    if kernel is None:
        notes.append("no kernel found for selected handler")
    if initrd is None and handler not in {"windows_setup"}:
        notes.append("no initrd found for selected handler")

    bios = _detect_bios(image)
    uefi = _detect_uefi(image)
    usb = bool(kernel) or handler == "eltorito_only"
    pxe = bool(handler_spec["pxe"]) and kernel is not None and initrd is not None
    if handler == "eltorito_only":
        notes.append("kernel and initrd live inside the El Torito boot image; USB loopback only")
    if pxe and not uefi:
        notes.append("image has no UEFI boot path; PXE deployable for BIOS clients only")
    if handler == "proxmox_installer" and pxe:
        notes.append("network boot embeds the whole ISO in the initrd; the client needs about twice the image size in RAM")

    version = _detect_version(image, matched)
    arch = _detect_arch(image)
    if handler_spec.get("arch"):
        arch = str(handler_spec["arch"])
    edition = _detect_edition(image, matched)

    return MediaMetadata(
        distro=resolved_distro,
        family=resolved_family,
        category=resolved_category,
        label=label,
        version=version,
        arch=arch,
        handler=handler,
        bios=bios,
        uefi=uefi,
        usb=usb,
        pxe=pxe,
        unattended=bool(unattended_profiles) and resolved_family == "debian" and pxe and handler == "debian_installer",
        auto_install=image.has("auto-installer-mode.toml"),
        edition=edition,
        notes=tuple(notes),
    )


def _match_distro(image: IsoImage, rules: ClassificationRules) -> dict[str, Any] | None:
    """Return the best matching distribution rule.

    A volume identifier match outranks layout markers, because several Debian
    derivatives share the ``live/filesystem.squashfs`` layout. Markers only
    decide between rules whose volume patterns matched, and are used as a
    fallback when no volume pattern matched at all.
    """
    volume = f"{image.volume_id} {image.path.name}".lower()
    volume_matches: list[tuple[int, dict[str, Any]]] = []
    marker_matches: list[tuple[int, dict[str, Any]]] = []
    for rule in rules.distros.values():
        markers = [str(m) for m in rule.get("markers", [])]
        marker_hits = sum(1 for marker in markers if image.has(marker))
        volume_hit = any(re.search(str(pattern), volume, re.IGNORECASE) for pattern in rule.get("volume", []))
        if volume_hit:
            volume_matches.append((marker_hits, rule))
        elif marker_hits:
            marker_matches.append((marker_hits, rule))
    if volume_matches:
        return sorted(volume_matches, key=lambda item: item[0], reverse=True)[0][1]
    if marker_matches:
        return sorted(marker_matches, key=lambda item: item[0], reverse=True)[0][1]
    return None


def _key_of(table: dict[str, dict[str, Any]], value: dict[str, Any]) -> str:
    """Return the key of ``value`` in ``table``."""
    for key, candidate in table.items():
        if candidate is value:
            return key
    return "unknown"


def _select_handler(image: IsoImage) -> str:
    """Pick the layout adapter with the best evidence in the image."""
    if _find(image, "install.*/vmlinuz") and _find(image, "install.*/initrd.gz"):
        return "debian_installer"
    if _find(image, "live/vmlinuz*") and _find(image, "live/initrd*"):
        return "debian_live"
    if _find(image, "casper/vmlinuz*"):
        return "casper_live"
    if image.has("images/pxeboot/vmlinuz"):
        return "rhel_installer"
    if image.has("boot/kernel/kernel"):
        return "freebsd_installer"
    if image.has("sources/boot.wim"):
        return "windows_setup"
    if image.has("boot/linux26") and image.has("boot/initrd.img"):
        return "proxmox_installer"
    if image.eltorito:
        return "eltorito_only"
    return "eltorito_only"


def _find(image: IsoImage, pattern: str) -> str | None:
    """Return the first image path matching a glob pattern."""
    if not pattern:
        return None
    matches = image.find(pattern)
    return matches[0] if matches else None


def _detect_bios(image: IsoImage) -> bool:
    """Return whether the image carries a legacy BIOS boot path."""
    if any(entry.platform == "bios" for entry in image.eltorito):
        return True
    return image.has("isolinux/isolinux.bin") or image.has_prefix("boot/grub/i386-pc")


def _detect_uefi(image: IsoImage) -> bool:
    """Return whether the image carries a UEFI boot path."""
    if any(entry.platform == "efi" for entry in image.eltorito):
        return True
    return any(
        image.has(path)
        for path in (
            "efi/boot/bootx64.efi",
            "efi/boot/bootaa64.efi",
            "efi/boot/bootia32.efi",
            "boot/grub/efi.img",
        )
    )


def _detect_version(image: IsoImage, matched: dict[str, Any] | None) -> str:
    """Detect a version string from metadata files, then the volume identifier."""
    evidence = [image.path.name, image.volume_id]
    for candidate in ("/.disk/info", ".disk/info", "/.treeinfo", ".treeinfo"):
        text = image.read_text(candidate)
        if text:
            evidence.append(text[:2048])
    for text in evidence:
        for pattern in VERSION_PATTERNS:
            found = pattern.search(text)
            if found:
                return found.group(1)
    return "unknown"


def _detect_arch(image: IsoImage) -> str:
    """Detect the target architecture from the volume identifier or kernel paths."""
    haystack = " ".join([image.path.name, image.volume_id, *sorted(image.files)[:200]]).lower()
    for name, pattern in ARCH_PATTERNS:
        if pattern.search(haystack):
            return name
    return "unknown"


def _detect_edition(image: IsoImage, matched: dict[str, Any] | None) -> str:
    """Return the edition slug declared by the matched distribution rule.

    An edition is an optional, ordered table of rules under ``editions`` in a
    distribution rule. Each rule matches its ``volume`` patterns against the same
    evidence used for distribution detection - the ISO volume identifier and the
    source file name - so a product variant is recognised from the image itself
    rather than from a display name. The first matching rule wins; distributions
    without edition rules stay unsuffixed.
    """
    if matched is None:
        return ""
    editions = matched.get("editions", {})
    if not isinstance(editions, dict):
        return ""
    evidence = f"{image.volume_id} {image.path.name}".lower()
    for edition, rule in editions.items():
        if not isinstance(rule, dict):
            continue
        patterns = [str(pattern) for pattern in rule.get("volume", [])]
        for pattern in patterns:
            if re.search(pattern, evidence, re.IGNORECASE):
                return _slug(str(edition))
    return ""


def _slug(value: str) -> str:
    """Return a lower-case slug safe to use as a media identifier segment."""
    return re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
