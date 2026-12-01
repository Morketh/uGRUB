"""Render the shared menu model into GRUB configuration.

Two renderers exist because the two targets genuinely differ: removable media
addresses files through the firmware device and filesystem UUIDs, while network
boot addresses them through HTTP from a fixed server. Both consume the same
:class:`~provisioning.grub.model.MenuModel`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from provisioning.errors import ValidationError
from provisioning.grub.model import UNATTENDED_LABEL, CategoryNode, DistroNode, MenuEntry, MenuModel

TEMPLATE_DIR = Path(__file__).parent / "templates"
THEME_FONTS = (
    "dejavu_32.pf2",
    "dejavu_sans_12.pf2",
    "dejavu_sans_14.pf2",
    "dejavu_sans_16.pf2",
    "dejavu_sans_24.pf2",
    "dejavu_sans_48.pf2",
    "terminus-12.pf2",
    "terminus-14.pf2",
    "terminus-16.pf2",
    "terminus-18.pf2",
)
PRESEED_TOKEN = re.compile(r"\{preseed:([a-z0-9][a-z0-9-]*)\}")


@dataclass(frozen=True)
class GrubOptions:
    """Renderer inputs.

    Attributes:
        theme: Theme directory name under ``themes/``.
        timeout: Menu timeout in seconds.
        uuid: Filesystem UUID used by removable media output.
        label: Filesystem label used by removable media output when no UUID is given.
        http_base: HTTP origin serving media and preseed, for example ``192.168.2.104:8080``.
        tftp_server: TFTP server address advertised to PXE clients.
        media_prefix: Path prefix of staged media inside the served HTTP root.
        preseed_prefix: Path prefix of generated preseed files.
        iso_base_url: HTTP origin serving the original ISO repository, empty
            when the repository is not served.
        iso_mount: Filesystem path of that repository, used to map a source
            ISO path onto ``iso_base_url``.
    """

    theme: str = "Stylish"
    timeout: int = 10
    uuid: str = ""
    label: str = "MULTIBOOT"
    http_base: str = "192.168.2.104:8080"
    tftp_server: str = "192.168.2.104"
    media_prefix: str = "/media"
    preseed_prefix: str = "/preseed"
    iso_base_url: str = ""
    iso_mount: str = ""

    def http_root(self) -> str:
        """Return the GRUB HTTP device expression for the configured server."""
        host, _, port = self.http_base.partition(":")
        suffix = f":{port}" if port else ""
        return f"(http,{host}{suffix})"

    def http_url(self) -> str:
        """Return the plain HTTP origin used in kernel arguments."""
        return f"http://{self.http_base}"

    def preseed_path(self, profile_id: str) -> str:
        """Return the preseed location for a profile."""
        return f"{self.preseed_prefix}/{profile_id}.cfg"


@dataclass
class RenderedMenu:
    """Rendered output for one target and firmware.

    Attributes:
        text: GRUB configuration text.
        target: Deployment target.
        firmware: ``bios`` or ``uefi``.
        preseed_files: Profile ids referenced by unattended entries.
        problems: Reference problems detected while rendering.
    """

    text: str
    target: str
    firmware: str
    preseed_files: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def render_removable_config(model: MenuModel, options: GrubOptions, firmware: str = "uefi") -> RenderedMenu:
    """Render removable-media GRUB configuration.

    Args:
        model: Menu model built for the ``usb`` target.
        options: Renderer options.
        firmware: ``bios`` or ``uefi``.

    Returns:
        The rendered menu.

    Raises:
        ValueError: If the model target or firmware is invalid.
    """
    if model.target != "usb":
        raise ValueError(f"removable renderer requires a usb model, got {model.target!r}")
    _require_firmware(firmware)

    search_line = f"search --no-floppy --fs-uuid --set=root {options.uuid}" if options.uuid else f"search --no-floppy --label --set=root {options.label}"
    header = _render_template(
        _load_header("usb", firmware),
        {
            "timeout": str(options.timeout),
            "search_line": search_line,
            "theme": options.theme,
            "font_lines": _font_lines(f"($root)/boot/grub/themes/{options.theme}"),
            "http_root": "",
        },
    )

    body: list[str] = []
    preseed_files: list[str] = []
    for category in model.categories:
        body.append(_usb_category(category, preseed_files))
    body.append(_power_footer())

    rendered = RenderedMenu(
        text="\n".join([header.rstrip(), "", *[chunk for chunk in body if chunk.strip()], ""]),
        target="usb",
        firmware=firmware,
        preseed_files=sorted(set(preseed_files)),
    )
    rendered.problems = validate_rendered(rendered)
    return rendered


def render_network_config(model: MenuModel, options: GrubOptions, firmware: str = "uefi") -> RenderedMenu:
    """Render PXE GRUB configuration.

    Args:
        model: Menu model built for the ``pxe`` target.
        options: Renderer options.
        firmware: ``bios`` or ``uefi``.

    Returns:
        The rendered menu.

    Raises:
        ValueError: If the model target or firmware is invalid.
    """
    if model.target != "pxe":
        raise ValueError(f"network renderer requires a pxe model, got {model.target!r}")
    _require_firmware(firmware)

    http_root = options.http_root()
    header = _render_template(
        _load_header("pxe", firmware),
        {
            "timeout": str(options.timeout),
            "search_line": "",
            "theme": options.theme,
            "font_lines": _font_lines(f"{http_root}/grub/themes/{options.theme}"),
            "http_root": http_root,
        },
    )

    body: list[str] = []
    preseed_files: list[str] = []
    for category in model.categories:
        body.append(_pxe_category(category, options, preseed_files))
    body.append(_power_footer())

    rendered = RenderedMenu(
        text="\n".join([header.rstrip(), "", *[chunk for chunk in body if chunk.strip()], ""]),
        target="pxe",
        firmware=firmware,
        preseed_files=sorted(set(preseed_files)),
    )
    rendered.problems = validate_rendered(rendered)
    return rendered


def validate_rendered(rendered: RenderedMenu) -> list[str]:
    """Check target-specific invariants of rendered output.

    Args:
        rendered: Rendered menu.

    Returns:
        Problems found; empty when the output is consistent with its target.
    """
    problems: list[str] = []
    text = rendered.text
    if rendered.target == "usb":
        if "http," in text:
            problems.append("usb output contains a network HTTP device")
        if "search --no-floppy --label" not in text and "search --no-floppy --fs-uuid" not in text:
            problems.append("usb output has no filesystem discovery statement")
        for stray in ("dhcp", "net_default_server", "pxe_"):
            if stray in text:
                problems.append(f"usb output contains PXE-only token {stray!r}")
    else:
        if "--fs-uuid" in text:
            problems.append("pxe output contains a USB UUID reference")
        if "--label" in text:
            problems.append("pxe output contains a filesystem label reference")
        if "insmod http" not in text:
            problems.append("pxe output does not load the http module")
        if not re.search(r"^\s*linux \(http,", text, re.MULTILINE):
            problems.append("pxe output has no HTTP kernel path")
    if not text.lstrip().startswith("#"):
        problems.append("generated output must start with a provenance header")
    return problems


def _load_header(target: str, firmware: str) -> str:
    """Load a header template for a target and firmware."""
    path = TEMPLATE_DIR / target / firmware / "header.cfg.tmpl"
    if not path.is_file():
        raise ValidationError(f"missing GRUB template: {path}")
    return path.read_text(encoding="utf-8")


def _render_template(template: str, values: dict[str, str]) -> str:
    """Replace ``[[name]]`` placeholders without touching GRUB ``$var`` syntax.

    ``string.Template`` cannot be used here: GRUB configuration is full of
    ``$root`` and ``$isofile`` references that would be treated as placeholders.
    """
    rendered = template
    for key, value in values.items():
        rendered = rendered.replace(f"[[{key}]]", value)
    unresolved = re.findall(r"\[\[[a-z_]+\]\]", rendered)
    if unresolved:
        raise ValidationError(f"unresolved template placeholders: {', '.join(sorted(set(unresolved)))}")
    return rendered


def _font_lines(theme_root: str) -> str:
    """Return loadfont statements for the configured theme."""
    return "\n".join(f"loadfont {theme_root}/{name}" for name in THEME_FONTS)


def _usb_category(category: CategoryNode, preseed_files: list[str]) -> str:
    """Render one USB category submenu."""
    lines = [f'submenu "{category.label}" --class {_class(category.category)} {{']
    for family in category.families:
        lines.append(f'  submenu "{family.label}" --class {_class(family.family)} {{')
        for distro in family.distros:
            lines.extend(_indent(_usb_distro(distro, preseed_files), 4))
        lines.append("  }")
    lines.append("}")
    return "\n".join(lines)


def _usb_distro(distro: DistroNode, preseed_files: list[str]) -> list[str]:
    """Render one distribution submenu for removable media."""
    lines = [f'submenu "{distro.label}" --class {_class(distro.label)} {{']
    for entry in distro.entries:
        record = _record_for(distro, entry)
        iso_path = _usb_iso_path(record)
        lines.append(f'menuentry "{_entry_label(entry, preseed_files)}" --class {_class(distro.label)} {{')
        lines.append('  set isofile="' + iso_path + '"')
        lines.append("  loopback loop ($root)$isofile")
        if entry.kernel.startswith("boot/kernel/"):
            lines.append(f"  kfreebsd (loop)/{entry.kernel} {_args(entry, 'usb', record)}".rstrip())
        else:
            lines.append(f"  linux (loop)/{entry.kernel} {_args(entry, 'usb', record, iso=True)}".rstrip())
            if entry.initrd:
                lines.append(f"  initrd (loop)/{entry.initrd}")
        lines.append("}")
    lines.append("}")
    return lines


def _pxe_category(category: CategoryNode, options: GrubOptions, preseed_files: list[str]) -> str:
    """Render one PXE category submenu."""
    lines = [f'submenu "{category.label}" --class {_class(category.category)} {{']
    for family in category.families:
        lines.append(f'  submenu "{family.label}" --class {_class(family.family)} {{')
        for distro in family.distros:
            lines.extend(_indent(_pxe_distro(distro, options, preseed_files), 4))
        lines.append("  }")
    lines.append("}")
    return "\n".join(lines)


def _pxe_distro(distro: DistroNode, options: GrubOptions, preseed_files: list[str]) -> list[str]:
    """Render one distribution submenu for network boot."""
    lines = [f'submenu "{distro.label}" --class {_class(distro.label)} {{']
    http_root = options.http_root()
    for entry in distro.entries:
        record = _record_for(distro, entry)
        payload = f"{http_root}{_staged_path(record, 'pxe')}/payload"
        lines.append(f'menuentry "{_entry_label(entry, preseed_files)}" --class {_class(distro.label)} {{')
        lines.append(f"  linux {payload}/{Path(entry.kernel).name} {_args(entry, 'pxe', record, options=options)}".rstrip())
        if entry.initrd:
            lines.append(f"  initrd {payload}/{Path(entry.initrd).name}")
        lines.append("}")
    lines.append("}")
    return lines


def _entry_label(entry: MenuEntry, preseed_files: list[str]) -> str:
    """Return the display label for an entry and record referenced profiles."""
    if entry.profile_id:
        preseed_files.append(entry.profile_id)
        return f"{UNATTENDED_LABEL}: {entry.label}"
    return entry.label


def _args(entry: MenuEntry, target: str, record, *, iso: bool = False, options: GrubOptions | None = None) -> str:  # noqa: ANN001
    """Return kernel arguments with preseed and payload placeholders resolved."""
    args: list[str] = []
    for argument in entry.args:
        if argument == "{payload:root}":
            resolved = _live_root_arg(record, target, options)
            if resolved:
                args.append(resolved)
            continue
        match = PRESEED_TOKEN.search(argument)
        if match:
            profile_id = match.group(1)
            if target == "pxe":
                base = options.http_url() if options else "http://"
                args.append(f"preseed/url={base}{('/preseed/' if options is None else options.preseed_path(profile_id))}")
            else:
                args.append(f"preseed/file=($root)/boot/grub/preseed/{profile_id}.cfg")
            continue
        args.append(argument)
    if iso and entry.kind == "normal" and entry.kernel.startswith("install."):
        args.append("iso-scan/filename=$isofile")
    if iso and entry.kernel.startswith("live/"):
        args.append("findiso=$isofile")
    return " ".join(args)


def _power_footer() -> str:
    """Return the shared power management entries."""
    return 'menuentry "Reboot Computer" --class restart {\n  reboot\n}\n\nmenuentry "Shutdown Computer" --class shutdown {\n  halt\n}'


def _record_for(distro: DistroNode, entry: MenuEntry):
    """Return the media record backing an entry."""
    for record in distro.media:
        if record.media_id == entry.media_id:
            return record
    raise ValidationError(f"entry references unknown media: {entry.media_id}")


def _staged_path(record, target: str) -> str:  # noqa: ANN001
    """Return the workspace relative staged path for a record and target."""
    state = record.targets.get(target)
    if state is None or not state.path:
        raise ValidationError(f"{record.media_id}: no staged path for target {target}")
    return "/" + state.path.strip("/")


def _usb_iso_path(record) -> str:  # noqa: ANN001
    """Return the ISO path as seen by the bootloader on removable media."""
    return f"/{_staged_path(record, 'usb').lstrip('/')}/{record.iso_filename}"


def _class(value: str) -> str:
    """Return a GRUB class token for a label."""
    return re.sub(r"[^a-z0-9-]+", "-", value.lower()).strip("-") or "os"


def _indent(chunk: str | list[str], spaces: int) -> list[str]:
    """Indent a block of lines."""
    pad = " " * spaces
    lines = chunk if isinstance(chunk, list) else chunk.splitlines()
    return [f"{pad}{line}" if line.strip() else line for line in lines]


def _require_firmware(firmware: str) -> None:
    if firmware not in {"bios", "uefi"}:
        raise ValueError(f"unknown firmware: {firmware!r}")


def _live_root_arg(record, target: str, options: GrubOptions | None) -> str:  # noqa: ANN001
    """Return the root-filesystem argument for a live image.

    A staged squashfs payload is preferred. When the image is staged by
    reference and its repository is served over HTTP, the original ISO is
    fetched instead of being duplicated into the content store.

    Args:
        record: Media record backing the entry.
        target: Deployment target.
        options: Renderer options, carrying the ISO repository mapping.

    Returns:
        A kernel argument, or an empty string when no source is available.
    """
    state = record.targets.get(target)
    if state is None:
        return ""
    squashfs = state.payloads.get("squashfs") if state.payloads else None
    if squashfs:
        if target == "usb":
            return "findiso=$isofile"
        if options is None:
            return ""
        return f"fetch={options.http_url()}/{state.path.strip('/')}/{squashfs}"
    if target != "pxe" or options is None or not options.iso_base_url or not options.iso_mount:
        return ""
    source = state.source_iso
    if not source:
        return ""
    try:
        relative = Path(source).resolve().relative_to(Path(options.iso_mount).resolve())
    except ValueError:
        return ""
    return f"fetch={options.iso_base_url.rstrip('/')}/{relative.as_posix()}"
