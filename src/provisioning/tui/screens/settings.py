"""Settings workspace: read-only configuration and validation."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Static

from provisioning.tui.state import UiState
from provisioning.tui.widgets.common import PanelTitle


class SettingsWorkspace(VerticalScroll):
    """Displays configuration as loaded, without editing production state."""

    def __init__(self, state: UiState) -> None:
        """Create the workspace.

        Args:
            state: Shared UI state.
        """
        super().__init__(id="settings")
        self.state = state

    def compose(self) -> ComposeResult:
        """Build the workspace."""
        yield PanelTitle("Configuration")
        yield Static("Loading...", id="settings-body")

    def on_mount(self) -> None:
        """Render configuration."""
        self.refresh_state()

    def refresh_state(self) -> None:
        """Reload configuration from disk."""
        app = self.state.application
        settings = app.settings
        health = app.health()
        lines = [
            f"repository     {app.repository}",
            f"content store  {app.workspace.root}",
            "",
            "PXE endpoints (config/pxe.toml):",
            f"  http base    {settings.http_base}",
            f"  tftp server  {settings.tftp_server}",
            f"  interface    {settings.interface}",
            f"  network      {settings.network}/{settings.netmask}",
            "",
            f"USB mount root {settings.mount_root}",
            f"filesystem label {settings.label}",
            f"menu theme     {settings.theme}  timeout {settings.timeout}s",
            "",
            f"themes         {', '.join(app.theme_names()) or 'none'}",
            "",
            "validation:",
            *(f"  {problem}" for problem in health),
        ]
        if not health:
            lines.append("  configuration is valid")
        self.query_one("#settings-body", Static).update("\n".join(lines))
