"""Profile workspace."""

from __future__ import annotations

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, DataTable, Static

from provisioning.api.models import ProfileView
from provisioning.errors import ProvisioningError
from provisioning.tui.screens.modals import TextScreen
from provisioning.tui.state import UiState
from provisioning.tui.widgets.common import PanelTitle


class ProfileWorkspace(Vertical):
    """Provisioning profiles resolved from the shared registry."""

    def __init__(self, state: UiState) -> None:
        """Create the workspace.

        Args:
            state: Shared UI state.
        """
        super().__init__(id="profiles")
        self.state = state

    def compose(self) -> ComposeResult:
        """Build the workspace."""
        with Horizontal(id="toolbar"):
            yield Button("Refresh", id="refresh", variant="primary")
            yield Button("Preview preseed", id="preview")
            yield Button("Packages", id="packages")
            yield Button("Validate all", id="validate")
        with Horizontal():
            with Vertical(classes="detail"):
                yield PanelTitle("Profiles")
                yield DataTable(id="profile-table", zebra_stripes=True)
            with Vertical(classes="detail"):
                yield PanelTitle("Details")
                yield Static("Select a profile.", id="profile-detail")

    def on_mount(self) -> None:
        """Configure the table and load profiles."""
        table = self.query_one("#profile-table", DataTable)
        table.add_columns("profile", "family", "label", "packages", "valid")
        table.cursor_type = "row"
        self.refresh_state()

    def refresh_state(self) -> None:
        """Reload profiles from the registry."""
        self._load()

    @work(thread=True, exclusive=True)
    def _load(self) -> None:
        """Read profiles off the UI thread."""
        try:
            views = self.state.profiles.views()
        except ProvisioningError as exc:
            self.app.call_from_thread(self.notify, str(exc), severity="error")
            return
        self.app.call_from_thread(self._apply, views)

    def _apply(self, views: list[ProfileView]) -> None:
        """Render the profile table."""
        table = self.query_one("#profile-table", DataTable)
        table.clear()
        for view in views:
            table.add_row(view.profile_id, view.family, view.label, str(len(view.packages)), "yes" if view.valid else "no", key=view.profile_id)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """Show the selected profile."""
        profile_id = str(event.row_key.value or "")
        if not profile_id:
            return
        self.state.selected_profile = profile_id
        try:
            view = self.state.profiles.get(profile_id)
        except ProvisioningError as exc:
            self.query_one("#profile-detail", Static).update(str(exc))
            return
        lines = [
            f"[b]{view.label}[/b]  ({view.profile_id})",
            f"family      {view.family}",
            f"targets     {', '.join(view.targets)}",
            f"valid       {'yes' if view.valid else 'no'}",
            "",
            "preseed fragments:",
            *(f"  {path}" for path in view.preseed_files),
            "",
            "package lists:",
            *(f"  {path}" for path in view.package_files),
            "",
            f"packages ({len(view.packages)}): {', '.join(view.packages)}",
        ]
        if view.problems:
            lines.extend(["", "problems:", *(f"  {problem}" for problem in view.problems)])
        self.query_one("#profile-detail", Static).update("\n".join(lines))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Handle toolbar actions."""
        if event.button.id == "refresh":
            self.refresh_state()
        elif event.button.id == "validate":
            self._validate()
        elif event.button.id == "preview":
            self._show_preview()
        elif event.button.id == "packages":
            self._show_packages()

    def _validate(self) -> None:
        problems = self.state.profiles.validate()
        body = "\n".join(problems) if problems else "Every profile composed and validated."
        self.app.push_screen(TextScreen("Profile validation", body))

    def _show_preview(self) -> None:
        profile_id = self.state.selected_profile
        if not profile_id:
            self.notify("Select a profile first", severity="warning")
            return
        self._preview(profile_id)

    @work(thread=True, exclusive=True)
    def _preview(self, profile_id: str) -> None:
        """Compose a preseed preview in the background."""
        try:
            preview = self.state.profiles.preview(profile_id)
        except ProvisioningError as exc:
            self.app.call_from_thread(self.notify, str(exc), severity="error")
            return
        body = preview.preseed
        if preview.problems:
            body += "\n\nproblems:\n" + "\n".join(f"  {problem}" for problem in preview.problems)
        self.app.call_from_thread(self.app.push_screen, TextScreen(f"Preseed preview: {profile_id}", body))

    def _show_packages(self) -> None:
        profile_id = self.state.selected_profile
        if not profile_id:
            self.notify("Select a profile first", severity="warning")
            return
        try:
            packages = self.state.profiles.package_manifest(profile_id).packages
        except ProvisioningError as exc:
            self.notify(str(exc), severity="error")
            return
        self.app.push_screen(TextScreen(f"Packages: {profile_id}", "\n".join(packages) or "no packages"))
