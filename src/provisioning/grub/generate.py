"""Render the shared menu model into GRUB configuration.

Two renderers exist because the two targets genuinely differ: removable media
addresses files through the firmware device and filesystem UUIDs, while network
boot addresses them through HTTP from a fixed server. Both consume the same
:class:`~provisioning.grub.model.MenuModel`.

Both emit a *menu tree* rather than one flat file. Every nested menu is written
to its own configuration file and reached with GRUB's ``configfile``, which is
what makes the "Back" and "Main Menu" navigation entries able to return to the
real parent level instead of always reloading the top-level menu.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from provisioning.errors import ValidationError
from provisioning.grub.model import DistroNode, MenuEntry, MenuModel

TEMPLATE_DIR = Path(__file__).parent / "templates"
MENU_DIR = "menu"
NAV_BACK = "Back"
NAV_MAIN = "Main Menu"
# GRUB modules the deployment publishes in the TFTP root next to core.0.
# ``linux16`` is not a builtin, so a BIOS diagnostic entry has to load it.
BIOS_MODULE_DIR = "grub/i386-pc"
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
        http_base: HTTP origin serving media and preseed, for example ``192.168.2.210``.
        tftp_server: TFTP server address advertised to PXE clients.
        media_prefix: Path prefix of staged media inside the served HTTP root.
        preseed_prefix: Path prefix of generated preseed files.
        iso_base_url: HTTP origin serving the original ISO repository, empty
            when the repository is not served.
        iso_mount: Filesystem path of that repository, used to map a source
            ISO path onto ``iso_base_url``.
        log_host: Remote syslog collector installer messages are sent to; empty
            disables installer log forwarding.
        log_port: UDP port of that collector.
        serial_console: Mirror the installer on ttyS0 as well as the graphical console.
        serial_baud: Baud rate for that console.
        serial_only: Use ttyS0 as the sole installer console. d-i draws its menus on
            every console it finds but only reads keystrokes from the one it owns, so
            a machine driven over a serial link must not also offer tty0 or the
            prompt is drawn where nobody can answer it.
        auto_boot: Let every menu level time out instead of waiting for a keypress,
            so a headless machine or a serial-only console reaches a profile
            without a human. Off by default: a nested menu that boots on its own
            is a surprise on an interactive server.
        boot_path: Menu labels to select on the way down, one per level, starting
            with the top-level menu. Empty means "entry 0 at every level", which
            lands on "Install normally"; naming the unattended profile instead
            boots that profile. Only used when ``auto_boot`` is on.
    """

    theme: str = "Stylish"
    timeout: int = 10
    uuid: str = ""
    label: str = "MULTIBOOT"
    http_base: str = ""
    tftp_server: str = ""
    media_prefix: str = "/media"
    preseed_prefix: str = "/preseed"
    iso_base_url: str = ""
    iso_mount: str = ""
    log_host: str = ""
    log_port: int = 514
    serial_console: bool = False
    serial_baud: int = 115200
    serial_only: bool = False
    auto_boot: bool = False
    boot_path: tuple[str, ...] = ()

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
class MenuNode:
    """One menu level of the rendered hierarchy.

    Attributes:
        key: Stable slug identifying the level; empty for the top-level menu.
        label: Display label of the level, empty for the top-level menu.
        klass: GRUB ``--class`` token used by the theme.
        parent: Key of the enclosing level, ``None`` for the top-level menu.
        entries: Boot entries shown directly at this level.
        children: Nested levels shown as submenus.
    """

    key: str
    label: str
    klass: str
    parent: str | None
    entries: list[tuple[MenuEntry, DistroNode]] = field(default_factory=list)
    children: list[MenuNode] = field(default_factory=list)


@dataclass
class RenderedMenu:
    """Rendered output for one target and firmware.

    Attributes:
        text: GRUB configuration text of the top-level menu.
        target: Deployment target.
        firmware: ``bios`` or ``uefi``.
        preseed_files: Profile ids referenced by unattended entries.
        problems: Reference problems detected while rendering.
        files: Additional menu level files, keyed by path relative to the
            firmware directory (for example ``menu/production.cfg``).
        entries: Number of boot entries the model contributed. An empty menu is
            valid; a populated one must carry a kernel path.
    """

    text: str
    target: str
    firmware: str
    preseed_files: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)
    entries: int = 0

    def combined_text(self) -> str:
        """Return the top-level menu plus every nested level, for inspection."""
        return "\n".join([self.text, *self.files.values()])


def build_menu_tree(model: MenuModel) -> MenuNode:
    """Build the navigable menu hierarchy for a model.

    Categories, families and distributions become nested levels. Entries that
    declare a ``group`` are collected into one submenu per group at their
    distribution level, so a set of installer profiles never floods the parent
    menu with long labels.

    Args:
        model: Menu model to lay out.

    Returns:
        The top-level node, with ``key`` empty.
    """
    root = MenuNode(key="", label="", klass="", parent=None)
    for category in model.categories:
        category_node = MenuNode(key=_slug(category.category), label=category.label, klass=_class(category.category), parent="")
        for family in category.families:
            family_key = f"{category_node.key}-{_slug(family.family)}"
            family_node = MenuNode(key=family_key, label=family.label, klass=_class(family.family), parent=category_node.key)
            for distro in family.distros:
                family_node.children.append(_distro_node(distro, family_key))
            category_node.children.append(family_node)
        root.children.append(category_node)
    return root


def _distro_node(distro: DistroNode, parent_key: str) -> MenuNode:
    """Return the node for one distribution, grouping its grouped entries."""
    media_id = distro.media[0].media_id if distro.media else _slug(distro.label)
    node = MenuNode(key=f"{parent_key}-{_slug(media_id)}", label=distro.label, klass=_class(distro.label), parent=parent_key)
    groups: dict[str, MenuNode] = {}
    for entry in distro.entries:
        if not entry.group:
            node.entries.append((entry, distro))
            continue
        group_node = groups.get(entry.group)
        if group_node is None:
            group_node = MenuNode(
                key=f"{node.key}-{_slug(entry.group)}",
                label=entry.group,
                klass=_class(entry.group),
                parent=node.key,
            )
            groups[entry.group] = group_node
            node.children.append(group_node)
        group_node.entries.append((entry, distro))
    return node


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

    tree = build_menu_tree(model)
    preseed_files: list[str] = []
    rendered = RenderedMenu(text="", target="usb", firmware=firmware, entries=model.entry_count)
    rendered.files = _render_levels(
        tree,
        preseed_files=preseed_files,
        render_entry=lambda entry, distro: _firmware_entry(entry, firmware, lambda: _usb_entry(entry, distro, preseed_files)),
        nav_ref=lambda key: f"($root)/boot/grub/{_level_path(key)}",
    )
    rendered.text = _assemble(header, tree, nav_ref=lambda key: f"($root)/boot/grub/{_level_path(key)}")
    rendered.preseed_files = sorted(set(preseed_files))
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
    header_text = _load_header("pxe", firmware)
    if options.auto_boot and options.boot_path:
        header_text = header_text.replace("set default=0", f'set default="{options.boot_path[0]}"')
    header = _render_template(
        header_text,
        {
            "timeout": str(options.timeout),
            "search_line": "",
            "theme": options.theme,
            "font_lines": _font_lines(f"{http_root}/grub/themes/{options.theme}"),
            "http_root": http_root,
        },
    )

    tree = build_menu_tree(model)
    preseed_files: list[str] = []
    nav_ref = lambda key: f"{http_root}/grub/{firmware}/{_level_path(key)}"  # noqa: E731
    rendered = RenderedMenu(text="", target="pxe", firmware=firmware, entries=model.entry_count)
    rendered.files = _render_levels(
        tree,
        preseed_files=preseed_files,
        render_entry=lambda entry, distro: _firmware_entry(entry, firmware, lambda: _pxe_entry(entry, distro, options, preseed_files)),
        nav_ref=nav_ref,
        auto_boot=options.auto_boot,
        timeout=options.timeout,
        boot_path=options.boot_path,
    )
    rendered.text = _assemble(header, tree, nav_ref=nav_ref)
    rendered.preseed_files = sorted(set(preseed_files))
    rendered.problems = validate_rendered(rendered)
    return rendered


def _level_path(key: str) -> str:
    """Return the path of a level file relative to the firmware directory."""
    return "grub.cfg" if not key else f"{MENU_DIR}/{key}.cfg"


def _render_levels(
    tree: MenuNode,
    *,
    preseed_files: list[str],
    render_entry,  # noqa: ANN001
    nav_ref,  # noqa: ANN001
    auto_boot: bool = False,
    timeout: int = 10,
    boot_path: tuple[str, ...] = (),
) -> dict[str, str]:
    """Render every level below the top-level menu.

    Returns:
        Level files keyed by path relative to the firmware directory.
    """
    files: dict[str, str] = {}
    depths = _node_depths(tree)
    for node in _walk(tree):
        if not node.key:
            continue
        body = _render_level(node, render_entry=render_entry, nav_ref=nav_ref)
        provenance = _level_header(node.key, auto_boot=auto_boot, timeout=timeout, boot_path=boot_path, depth=depths[node.key])
        files[_level_path(node.key)] = f"{provenance}\n{body}"
    return files


def _node_depths(tree: MenuNode) -> dict[str, int]:
    """Return the menu depth of every level, with the top-level menu at 0."""
    depths: dict[str, int] = {}

    def walk(node: MenuNode, depth: int) -> None:
        if node.key:
            depths[node.key] = depth
        for child in node.children:
            walk(child, depth + 1)

    walk(tree, 0)
    return depths


def _default_line(boot_path: tuple[str, ...], index: int) -> str:
    """Return the ``set default`` line for one level, or an empty string."""
    if index < len(boot_path):
        return f'set default="{boot_path[index]}"\n'
    return "set default=0\n"


def _level_header(key: str, *, auto_boot: bool, timeout: int, boot_path: tuple[str, ...], depth: int) -> str:
    """Render the provenance banner and the timeout policy of one level file."""
    banner = f"# Generated by ugrpc: menu level {key}.\n"
    if not auto_boot:
        return banner + "# Timeouts are disabled here so a nested menu never boots on its own.\nset timeout=-1\n"
    chosen = boot_path[depth] if depth < len(boot_path) else "entry 0"
    header = banner + f"# auto_boot is on: {chosen!r} is taken after {timeout}s without a keypress.\n"
    return header + _default_line(boot_path, depth) + f"set timeout={timeout}\n"


def _render_level(node: MenuNode, *, render_entry, nav_ref) -> str:  # noqa: ANN001
    """Render one menu level: its entries, its submenus and its navigation."""
    lines: list[str] = []
    for entry, distro in node.entries:
        lines.extend(render_entry(entry, distro))
        lines.append("")
    for child in node.children:
        lines.append(f'submenu "{child.label}" --class {child.klass} {{')
        lines.append(f"  configfile {nav_ref(child.key)}")
        lines.append("}")
        lines.append("")
    lines.extend(_navigation(node, nav_ref=nav_ref))
    return "\n".join(lines).rstrip() + "\n"


def _navigation(node: MenuNode, *, nav_ref) -> list[str]:  # noqa: ANN001
    """Return the navigation entries for a level.

    The top-level menu has no parent, so it carries neither entry. A level
    directly below the top has the top-level menu as both parent and main menu,
    so it carries only "Main Menu" rather than two entries that do the same
    thing.
    """
    lines: list[str] = []
    if not node.key:
        return lines
    if node.parent:
        lines.extend(_nav_entry(NAV_BACK, "navigation-back", nav_ref(node.parent)))
    lines.extend(_nav_entry(NAV_MAIN, "navigation-main", nav_ref("")))
    return lines


def _nav_entry(label: str, klass: str, target: str) -> list[str]:
    """Return one navigation menuentry."""
    return [f'menuentry "{label}" --class {klass} {{', f"  configfile {target}", "}"]


def _assemble(header: str, tree: MenuNode, *, nav_ref) -> str:  # noqa: ANN001
    """Return the top-level menu file."""
    body = _render_level(tree, render_entry=lambda entry, distro: [], nav_ref=nav_ref)
    return "\n".join([header.rstrip(), "", body.rstrip(), "", _power_footer(), ""])


def _walk(node: MenuNode):
    """Yield a node and every descendant, depth first."""
    yield node
    for child in node.children:
        yield from _walk(child)


def validate_rendered(rendered: RenderedMenu) -> list[str]:
    """Check target-specific invariants of rendered output.

    Args:
        rendered: Rendered menu.

    Returns:
        Problems found; empty when the output is consistent with its target.
    """
    problems: list[str] = []
    text = rendered.combined_text()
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
        if rendered.entries and not re.search(r"^\s*linux \(http,", text, re.MULTILINE):
            problems.append("pxe output has no HTTP kernel path")
    if not rendered.text.lstrip().startswith("#"):
        problems.append("generated output must start with a provenance header")
    problems.extend(_validate_navigation(rendered))
    return problems


def _validate_navigation(rendered: RenderedMenu) -> list[str]:
    """Check that every navigation entry points at a level that exists.

    Level files are all addressed by file name within one directory, so a
    ``configfile`` target is valid when its last path component names the
    top-level menu or one of the rendered level files.
    """
    problems: list[str] = []
    known = {Path(_level_path("")).name}
    known.update(Path(path).name for path in rendered.files)
    for path, text in ((_level_path(""), rendered.text), *rendered.files.items()):
        for target in re.findall(r"^\s*configfile (\S+)$", text, re.MULTILINE):
            if Path(target).name not in known:
                problems.append(f"{path}: configfile target does not exist: {target}")
        labels = re.findall(r'^menuentry "([^"]+)"', text, re.MULTILINE)
        duplicates = {label for label in labels if labels.count(label) > 1}
        if duplicates:
            problems.append(f"{path}: duplicate menu entries: {', '.join(sorted(duplicates))}")
        if NAV_BACK in labels and NAV_MAIN not in labels:
            problems.append(f"{path}: {NAV_BACK} without {NAV_MAIN}")
        if not path and (NAV_BACK in labels or NAV_MAIN in labels):
            problems.append("top-level menu must not carry navigation entries")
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


def _usb_entry(entry: MenuEntry, distro: DistroNode, preseed_files: list[str]) -> list[str]:
    """Render one removable-media boot entry."""
    if entry.loader:
        # A standalone image is staged next to the GRUB configuration rather than
        # inside an ISO, so it is loaded straight from the boot partition.
        return [
            f'menuentry "{entry.label}" --class {_class(distro.label)} {{',
            f"  {entry.loader} ($root)/boot/grub/tools/{entry.path}",
            "}",
        ]
    record = _record_for(distro, entry)
    iso_path = _usb_iso_path(record)
    lines = [f'menuentry "{_entry_label(entry, preseed_files)}" --class {_class(distro.label)} {{']
    lines.append('  set isofile="' + iso_path + '"')
    lines.append("  loopback loop ($root)$isofile")
    if entry.kernel.startswith("boot/kernel/"):
        lines.append(f"  kfreebsd (loop)/{entry.kernel} {_args(entry, 'usb', record)}".rstrip())
    else:
        lines.append(f"  linux (loop)/{entry.kernel} {_args(entry, 'usb', record, iso=True)}".rstrip())
        if entry.initrd:
            lines.append(f"  initrd (loop)/{entry.initrd}")
    lines.append("}")
    return lines


def _pxe_entry(entry: MenuEntry, distro: DistroNode, options: GrubOptions, preseed_files: list[str]) -> list[str]:
    """Render one network boot entry."""
    http_root = options.http_root()
    if entry.loader:
        # Diagnostics ship a firmware image instead of a kernel: a UEFI
        # application is chainloaded, a BIOS image is loaded through the 16-bit
        # boot protocol.
        # Tool images live in the same media tree as installer payloads, so the
        # target segment is part of their served path.
        image = f"{http_root}{options.media_prefix}/pxe/{entry.path}"
        lines = [f'menuentry "{entry.label}" --class {_class(distro.label)} {{']
        if entry.loader == "linux16":
            # `linux16` is a GRUB module, not a builtin, and the HTTP tree does
            # not publish the i386-pc module set: the deployment installs it in
            # the TFTP root next to core.0. Loading it from (tftp,...) is the
            # difference between the entry booting and GRUB answering
            # "can't find command `linux16'" after fetching nothing at all.
            lines.append(f"  insmod (tftp,{options.tftp_server})/{BIOS_MODULE_DIR}/linux16.mod")
        lines.append(f"  {entry.loader} {image}")
        lines.append("}")
        return lines
    record = _record_for(distro, entry)
    payload = f"{http_root}{_staged_path(record, 'pxe')}/payload"
    lines = [f'menuentry "{_entry_label(entry, preseed_files)}" --class {_class(distro.label)} {{']
    lines.append(f"  linux {payload}/{Path(entry.kernel).name} {_args(entry, 'pxe', record, options=options)}".rstrip())
    if entry.initrd:
        lines.append(f"  initrd {payload}/{Path(entry.initrd).name}")
    lines.append("}")
    return lines


def _firmware_entry(entry: MenuEntry, firmware: str, render) -> list[str]:  # noqa: ANN001
    """Render an entry, skipping images that belong to the other firmware.

    A UEFI application cannot run on BIOS and a 32-bit BIOS image cannot run on
    UEFI, so offering either one in the wrong menu only produces a boot failure
    at the moment an operator is already in trouble.
    """
    if entry.firmware and entry.firmware != firmware:
        return []
    return render()


def _entry_label(entry: MenuEntry, preseed_files: list[str]) -> str:
    """Return the display label for an entry and record referenced profiles."""
    if entry.profile_id:
        preseed_files.append(entry.profile_id)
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
        if argument == "{debug:serial}":
            if target == "pxe" and options is not None and options.serial_console:
                baud = options.serial_baud
                if options.serial_only:
                    args.append(f"console=ttyS0,{baud}n8")
                else:
                    # Measured behaviour, both orders: as soon as ttyS0 is on the command
                    # line the installer writes its dialogs there, and the graphical
                    # console keeps only the kernel log and freezes on its last line —
                    # which operators read as a hang after the boot menu. Ordering the
                    # consoles does not change that.
                    #
                    # So serial exists for debugging only, never as the production
                    # default: with `serial = false` the installer draws on the machine's
                    # own screen, and `serial_only` moves it to the serial port for a
                    # headless session. ttyS0 is still named first so that /dev/console
                    # is tty0 if a future image ever honours it.
                    args.extend([f"console=ttyS0,{baud}n8", "console=tty0"])
            continue
        if argument == "{debug:log}":
            if target == "pxe" and options is not None and options.log_host:
                args.extend(
                    [
                        f"log_host={options.log_host}",
                        f"log_port={options.log_port}",
                    ]
                )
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


def _slug(value: str) -> str:
    """Return a stable, filesystem-safe slug for a label or id."""
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "level"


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
