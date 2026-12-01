"""PXE provisioning workspace."""

from __future__ import annotations

from textual import work
from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.widgets import Button, DataTable, Static, TabbedContent, TabPane

from provisioning.api.models import PxeConfigView
from provisioning.errors import ProvisioningError
from provisioning.tui.screens.modals import TextScreen
from provisioning.tui.state import UiState


class PxeWorkspace(Vertical):
    """Network boot configuration, artifacts and diagnostics."""

    def __init__(self, state: UiState) -> None:
        """Create the workspace.

        Args:
            state: Shared UI state.
        """
        super().__init__(id="pxe")
        self.state = state

    def compose(self) -> ComposeResult:
        """Build the tabbed workspace."""
        with TabbedContent(initial="tab-overview"):
            with TabPane("Overview", id="tab-overview"):
                yield Static("Loading...", id="pxe-overview")
            with TabPane("Network", id="tab-network"):
                yield Static("Loading...", id="pxe-network")
            with TabPane("Bootloaders", id="tab-bootloaders"):
                yield DataTable(id="bootloader-table", zebra_stripes=True)
                yield Static("", id="bootloader-report")
            with TabPane("Menus", id="tab-menus"), VerticalScroll():
                yield Static("Loading...", id="pxe-menus")
            with TabPane("Preseed", id="tab-preseed"):
                yield Static("Loading...", id="pxe-preseed")
            with TabPane("Services", id="tab-services"):
                yield DataTable(id="service-table", zebra_stripes=True)
            with TabPane("Clients", id="tab-clients"):
                yield Static("Loading...", id="pxe-clients")
            with TabPane("Diagnostics", id="tab-diagnostics"):
                with VerticalScroll():
                    yield DataTable(id="diagnostic-table", zebra_stripes=True)
                yield Button("Re-run diagnostics", id="diagnose", variant="primary")

    def on_mount(self) -> None:
        """Configure tables and load state."""
        self.query_one("#bootloader-table", DataTable).add_columns("file", "firmware", "arch", "status", "size", "sha256")
        self.query_one("#service-table", DataTable).add_columns("service", "container", "configured", "state", "ports")
        self.query_one("#diagnostic-table", DataTable).add_columns("check", "status", "detail")
        self.refresh_state()

    def refresh_state(self) -> None:
        """Reload every PXE tab."""
        self._load()

    @work(thread=True, exclusive=True)
    def _load(self) -> None:
        """Collect PXE state off the UI thread."""
        try:
            config = self.state.pxe.config()
            entries = self.state.pxe.bootloaders()
            services = self.state.pxe.services()
            clients, client_note = self.state.pxe.clients()
            diagnostics = self.state.pxe.diagnostics()
            menus = {firmware: self._safe_preview(firmware) for firmware in ("bios", "uefi")}
        except ProvisioningError as exc:
            self.app.call_from_thread(self.notify, str(exc), severity="error")
            return
        self.app.call_from_thread(self._apply, config, entries, services, diagnostics, menus, client_note)

    def _safe_preview(self, firmware: str) -> str:
        """Return a menu preview, or the error that prevented it."""
        try:
            return self.state.pxe.menu_preview(firmware)
        except ProvisioningError as exc:
            return f"unavailable: {exc}"

    def _apply(self, config: PxeConfigView, entries, services, diagnostics, menus, client_note) -> None:  # noqa: ANN001
        """Render collected PXE state."""
        self.query_one("#pxe-overview", Static).update(
            "\n".join(
                [
                    f"HTTP endpoint     {config.http_base}",
                    f"TFTP server       {config.tftp_server}",
                    f"interface         {config.interface}",
                    f"network           {config.network}/{config.netmask}",
                    f"media staged      {config.media_count}",
                    f"preseed files     {len(config.preseed_files)}",
                    f"dnsmasq config    {'generated' if config.dnsmasq_present else 'missing'}  {config.dnsmasq_path}",
                    f"validation        {'pass' if config.valid else 'problems'}",
                ]
                + [f"warning: {warning}" for warning in config.warnings]
            )
        )
        self.query_one("#pxe-network", Static).update(
            "\n".join(
                [
                    "Configured values (config/pxe.toml):",
                    f"  http base     {config.http_base}",
                    f"  tftp server   {config.tftp_server}",
                    f"  interface     {config.interface}",
                    f"  network       {config.network}",
                    f"  netmask       {config.netmask}",
                    "",
                    "Detected values are never substituted for configured ones.",
                    "No service is started, stopped or reconfigured by this application.",
                ]
            )
        )

        bootloader_table = self.query_one("#bootloader-table", DataTable)
        bootloader_table.clear()
        for entry in entries:
            size = f"{entry.size_bytes / 1024:.0f} KiB" if entry.exists else "-"
            bootloader_table.add_row(entry.name, entry.firmware, entry.architecture, entry.status, size, entry.sha256[:16] or "-")
        report = [f"missing: {path}" for path in self.state.pxe.missing_bootloaders()]
        self.query_one("#bootloader-report", Static).update("\n".join(report) if report else "Required loaders present.")

        self.query_one("#pxe-menus", Static).update("\n\n".join(f"=== {firmware.upper()} ===\n{text}" for firmware, text in menus.items()))
        preseed = config.preseed_files or ("none generated",)
        self.query_one("#pxe-preseed", Static).update(
            "Generated preseed files:\n"
            + "\n".join(f"  {name}" for name in preseed)
            + "\n\nProfiles are composed from the shared registry; previews are available in the Profiles workspace."
        )

        service_table = self.query_one("#service-table", DataTable)
        service_table.clear()
        for service in services:
            service_table.add_row(service.name, service.container, "yes" if service.configured else "no", service.state, ", ".join(service.ports))

        self.query_one("#pxe-clients", Static).update(client_note)

        diagnostic_table = self.query_one("#diagnostic-table", DataTable)
        diagnostic_table.clear()
        for check in diagnostics:
            diagnostic_table.add_row(check.check_id, check.status, check.detail)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Handle tab actions."""
        if event.button.id == "diagnose":
            self.refresh_state()

    def preview_menus(self) -> None:
        """Open the current menus in a modal for copying."""
        texts = {firmware: self._safe_preview(firmware) for firmware in ("bios", "uefi")}
        body = "\n\n".join(f"=== {name.upper()} ===\n{text}" for name, text in texts.items())
        self.app.push_screen(TextScreen("Network menus", body))
