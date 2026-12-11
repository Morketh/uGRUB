"""Application service: one object the CLI, TUI and automation share.

It owns path resolution, lazily loaded configuration and the operation history.
Nothing here is presentation specific.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from provisioning.api.history import OperationHistory
from provisioning.api.models import DashboardView
from provisioning.errors import ProvisioningError, ValidationError
from provisioning.media.detect import ClassificationRules
from provisioning.media.manifest import MediaManifest
from provisioning.netif import host_ipv4
from provisioning.profiles.load import ProfileRegistry
from provisioning.workspace import Workspace


@dataclass(frozen=True)
class PxeSettings:
    """PXE endpoint and network settings loaded from ``config/pxe.toml``.

    Attributes:
        http_base: HTTP origin used by menus and preseed URLs; empty when the
            configuration leaves it to this host's own address.
        tftp_server: TFTP server address advertised to clients; empty when the
            configuration leaves it to this host's own address.
        interface: Server interface on the provisioning segment.
        network: Proxy-DHCP network address.
        netmask: Network mask.
        theme: Menu theme directory name.
        timeout: Menu timeout in seconds.
        mount_root: Default USB mount root.
        label: Default USB filesystem label.
        media_prefix: HTTP path prefix for staged media.
        preseed_prefix: HTTP path prefix for preseed files.
        store_root: Container path where the content store is mounted.
        iso_root: Container path where the source ISO repository is mounted.
        themes_root: Container path where the repository GRUB themes are mounted.
        bootfile: Bootfile name at the TFTP root, as advertised to UEFI PXE clients.
        bios_bootfile: Bootfile name at the TFTP root for legacy BIOS clients.
        sources_mount: Read-only ISO repository path, empty when unset.
        sources_http_prefix: HTTP path the source repository is served on.
        log_host: Remote syslog collector for installer debugging, empty when unset.
        log_port: UDP port of that collector.
        serial_console: Whether installer entries also open a serial console.
        serial_only: Whether that console replaces tty0 instead of mirroring it.
        auto_boot: Whether nested menu levels time out instead of waiting.
        boot_path: Labels selected on the way down when ``auto_boot`` is on.
        serial_baud: Baud rate used for that console.
        proxmox_timezone: Reusable PXE default for generated Proxmox answer files.
        proxmox_filesystem: Reusable filesystem default for those files.
    """

    http_base: str = ""
    tftp_server: str = ""
    interface: str = "vmbr0"
    network: str = "192.168.2.0"
    netmask: str = "255.255.255.0"
    theme: str = "Stylish"
    timeout: int = 10
    mount_root: str = "/mnt/ugrub"
    label: str = "MULTIBOOT"
    media_prefix: str = "/media"
    preseed_prefix: str = "/preseed"
    store_root: str = "/srv/ugrub"
    iso_root: str = "/srv/iso"
    themes_root: str = "/srv/themes"
    bootfile: str = "grubnetx64.efi"
    bios_bootfile: str = "grub/i386-pc/core.0"
    sources_mount: str = ""
    sources_http_prefix: str = ""
    log_host: str = ""
    log_port: int = 514
    serial_console: bool = False
    serial_only: bool = False
    auto_boot: bool = False
    boot_path: tuple[str, ...] = ()
    serial_baud: int = 115200
    # Reusable Proxmox answer-file defaults: generalized, overridable per run.
    proxmox_timezone: str = "UTC"
    proxmox_filesystem: str = "ext4"


def _endpoints(http: dict, tftp: dict, interface: str) -> tuple[str, str]:
    """Return the HTTP origin and TFTP address, resolving either when unset.

    An empty key means "this host": the configuration deliberately carries no
    address, and the deployment fills it from the address the machine actually
    holds. That keeps a menu from advertising a host that has moved, which is
    how the PXE tree ended up pointing at a decommissioned node.

    Args:
        http: Parsed ``[http]`` table.
        tftp: Parsed ``[tftp]`` table.
        interface: Server interface on the provisioning segment.

    Returns:
        ``(http_base, tftp_server)`` ready for the renderer.

    Raises:
        ValidationError: When an unset endpoint cannot be resolved.
    """
    base = str(http.get("base", "")).strip()
    server = str(tftp.get("server", "")).strip()
    if base and server:
        return base, server
    address = host_ipv4(interface)
    if not base:
        port = int(http.get("port", 80) or 80)
        base = address if port == 80 else f"{address}:{port}"
    if not server:
        server = address
    return base, server


def load_pxe_settings(repository: Path) -> PxeSettings:
    """Load PXE settings, falling back to defaults when the file is absent.

    Args:
        repository: Repository root.

    Returns:
        Parsed settings.

    Raises:
        ValidationError: If the configuration file is malformed or has an
            invalid type for a known key.
    """
    path = repository / "config" / "pxe.toml"
    if not path.is_file():
        address = host_ipv4()
        return PxeSettings(http_base=address, tftp_server=address)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValidationError(f"invalid PXE configuration: {exc}") from exc

    http = data.get("http", {})
    tftp = data.get("tftp", {})
    network = data.get("network", {})
    menu = data.get("menu", {})
    usb = data.get("usb", {})
    try:
        interface = str(network.get("interface", "vmbr0"))
        http_base, tftp_server = _endpoints(http, tftp, interface)
        return PxeSettings(
            http_base=http_base,
            tftp_server=tftp_server,
            interface=interface,
            network=str(network.get("network", "192.168.2.0")),
            netmask=str(network.get("netmask", "255.255.255.0")),
            theme=str(menu.get("theme", "Stylish")),
            timeout=int(menu.get("timeout", 10)),
            mount_root=str(usb.get("mount_root", "/mnt/ugrub")),
            label=str(usb.get("label", "MULTIBOOT")),
            media_prefix=str(http.get("media_prefix", "/media")),
            preseed_prefix=str(http.get("preseed_prefix", "/preseed")),
            store_root=str(http.get("root", "/srv/ugrub")),
            iso_root=str(http.get("iso_root", "/srv/iso")),
            themes_root=str(http.get("themes_root", "/srv/themes")),
            bootfile=str(tftp.get("bootfile", "grubnetx64.efi")),
            bios_bootfile=str(tftp.get("bios_bootfile", "grub/i386-pc/core.0")),
            sources_mount=str(data.get("sources", {}).get("mount", "")),
            sources_http_prefix=str(data.get("sources", {}).get("http_prefix", "")),
            log_host=str(data.get("logging", {}).get("host", "")),
            log_port=int(data.get("logging", {}).get("port", 514) or 514),
            serial_console=bool(data.get("console", {}).get("serial", False)),
            serial_only=not bool(data.get("console", {}).get("graphical", True)),
            auto_boot=bool(menu.get("auto_boot", False)),
            boot_path=tuple(str(item) for item in menu.get("boot_path", ()) or ()),
            serial_baud=int(data.get("console", {}).get("baud", 115200) or 115200),
            proxmox_timezone=str(data.get("proxmox", {}).get("timezone", "UTC")),
            proxmox_filesystem=str(data.get("proxmox", {}).get("filesystem", "ext4")),
        )
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"invalid value in {path}: {exc}") from exc


class ProvisioningApplication:
    """Shared application service.

    Attributes:
        repository: Repository root holding config, profiles and themes.
        workspace: Content store root for media, manifests and generated output.
        history: Operation history.
    """

    def __init__(self, repository: Path | None = None, root: Path | None = None) -> None:
        """Resolve paths and load configuration.

        Args:
            repository: Repository root, defaults to the checkout containing the package.
            root: Content store root, defaults to ``<repository>/state``.
        """
        self.repository = Path(repository or Path(__file__).resolve().parents[3]).resolve()
        self.workspace = Workspace(root=Path(root or self.repository / "state").resolve())
        self._rules: ClassificationRules | None = None
        self._registry: ProfileRegistry | None = None
        self._manifest: MediaManifest | None = None
        self.history = OperationHistory(self.workspace.root / "history" / "operations.jsonl")

    @property
    def rules(self) -> ClassificationRules:
        """Return classification rules, loading them on first use."""
        if self._rules is None:
            self._rules = ClassificationRules.load(self.repository / "config")
        return self._rules

    @property
    def registry(self) -> ProfileRegistry:
        """Return the profile registry, loading it on first use."""
        if self._registry is None:
            self._registry = ProfileRegistry.load(self.repository)
        return self._registry

    @property
    def manifest(self) -> MediaManifest:
        """Return the media manifest, loading it on first use."""
        if self._manifest is None:
            self._manifest = MediaManifest.load(self.workspace.manifest_path)
        return self._manifest

    @property
    def settings(self) -> PxeSettings:
        """Return PXE settings read from configuration."""
        return load_pxe_settings(self.repository)

    @property
    def themes_dir(self) -> Path:
        """Return the directory holding GRUB themes."""
        return self.repository / "grub" / "themes"

    def reload(self) -> None:
        """Drop cached configuration so the next access re-reads the filesystem."""
        self._rules = None
        self._registry = None
        self._manifest = None

    def save_manifest(self) -> None:
        """Persist the manifest and drop the cached copy."""
        self.manifest.save(self.workspace.manifest_path)
        self._manifest = None

    def theme_names(self) -> list[str]:
        """Return available theme directory names sorted."""
        if not self.themes_dir.is_dir():
            return []
        return sorted(path.name for path in self.themes_dir.iterdir() if path.is_dir())

    def dashboard(self) -> DashboardView:
        """Collect aggregated state for the dashboard.

        Returns:
            A snapshot built from the manifest, the profile registry, live USB
            discovery and the generated PXE artifacts.
        """
        from provisioning.api.media import MediaService
        from provisioning.api.menus import MenuService, grub_options
        from provisioning.api.models import DashboardView
        from provisioning.api.profiles import ProfileService
        from provisioning.api.pxe import PxeService
        from provisioning.api.usb import UsbService

        media_service = MediaService(self)
        profile_service = ProfileService(self)
        menu_service = MenuService(self)
        media_views = media_service.views()
        profile_views = profile_service.views()

        by_category: dict[str, int] = {}
        for view in media_views:
            by_category[view.category] = by_category.get(view.category, 0) + 1

        try:
            usb_views, usb_error = UsbService(self).discover()
        except ProvisioningError as exc:  # pragma: no cover - discovery raises rarely
            usb_views, usb_error = [], str(exc)

        pxe = PxeService(self)
        pxe_config = pxe.config()

        options = grub_options(self)
        menu_problems: list[str] = []
        if self.manifest.records:
            try:
                menu_problems = menu_service.validate(("pxe",), options)
            except ProvisioningError as exc:
                menu_problems = [str(exc)]

        warnings: list[str] = []
        if usb_error:
            warnings.append(f"USB discovery unavailable: {usb_error}")
        if not media_views:
            warnings.append("no media registered yet")
        if pxe_config.warnings:
            warnings.extend(pxe_config.warnings)

        return DashboardView(
            media_total=len(media_views),
            media_by_category=by_category,
            media_usb_staged=len(media_service.views("usb")),
            media_pxe_staged=len(media_service.views("pxe")),
            profiles_total=len(profile_views),
            profiles_invalid=sum(1 for view in profile_views if not view.valid),
            usb_devices=tuple(usb_views),
            usb_eligible=sum(1 for view in usb_views if view.eligible),
            usb_error=usb_error,
            pxe=pxe_config,
            bootloaders=tuple(pxe.bootloaders()),
            menu_validation=tuple(menu_problems),
            recent_operations=tuple(self.history.list(limit=12)),
            warnings=tuple(warnings),
        )

    def health(self) -> list[str]:
        """Return configuration problems that block the application.

        Returns:
            Problems; an empty list means the configuration is usable.
        """
        problems: list[str] = []
        for relative in ("config/families.toml", "config/media-categories.toml", "config/profiles.toml"):
            if not (self.repository / relative).is_file():
                problems.append(f"missing configuration: {relative}")
        for loader in (lambda: self.rules, lambda: self.registry):
            try:
                loader()
            except ProvisioningError as exc:
                problems.append(str(exc))
        if not self.theme_names():
            problems.append("no GRUB themes found under grub/themes")
        return problems
