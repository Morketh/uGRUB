"""Textual application shell: navigation, workspaces and status bar."""

from __future__ import annotations

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import ContentSwitcher, Footer, Header, Label, ListItem, ListView, Static

from provisioning.api.application import ProvisioningApplication
from provisioning.tui.screens.dashboard import DashboardWorkspace
from provisioning.tui.screens.history import HistoryWorkspace
from provisioning.tui.screens.media import MediaWorkspace
from provisioning.tui.screens.profiles import ProfileWorkspace
from provisioning.tui.screens.pxe import PxeWorkspace
from provisioning.tui.screens.settings import SettingsWorkspace
from provisioning.tui.screens.usb import UsbWorkspace
from provisioning.tui.state import WORKSPACE_LABELS, UiState, Workspace

NAV_ORDER: tuple[str, ...] = (
    Workspace.DASHBOARD,
    Workspace.MEDIA,
    Workspace.PROFILES,
    Workspace.USB,
    Workspace.PXE,
    Workspace.HISTORY,
    Workspace.SETTINGS,
)

WORKSPACE_WIDGETS = {
    Workspace.DASHBOARD: DashboardWorkspace,
    Workspace.MEDIA: MediaWorkspace,
    Workspace.PROFILES: ProfileWorkspace,
    Workspace.USB: UsbWorkspace,
    Workspace.PXE: PxeWorkspace,
    Workspace.HISTORY: HistoryWorkspace,
    Workspace.SETTINGS: SettingsWorkspace,
}


class MainScreen(Screen):
    """Sidebar navigation plus the active workspace."""

    BINDINGS = [
        Binding("d", "goto('dashboard')", "Dashboard"),
        Binding("m", "goto('media')", "Media"),
        Binding("p", "goto('profiles')", "Profiles"),
        Binding("u", "goto('usb')", "USB"),
        Binding("x", "goto('pxe')", "PXE"),
        Binding("h", "goto('history')", "History"),
        Binding("s", "goto('settings')", "Settings"),
        Binding("ctrl+r", "refresh", "Refresh"),
        Binding("question_mark", "help", "Help"),
    ]

    def __init__(self, state: UiState, workspace: str) -> None:
        """Create the main screen.

        Args:
            state: Shared UI state.
            workspace: Initial workspace name.
        """
        super().__init__()
        self.state = state
        self._workspace = workspace if workspace in WORKSPACE_WIDGETS else Workspace.DASHBOARD

    def compose(self) -> ComposeResult:
        """Build the shell."""
        yield Header(show_clock=True)
        with Horizontal():
            with Vertical(id="sidebar"):
                yield Static("uGRUB Console", classes="brand")
                items = [ListItem(Label(WORKSPACE_LABELS[name]), id=f"nav-{name}") for name in NAV_ORDER]
                yield ListView(*items, id="nav")
            with Vertical(id="content"), ContentSwitcher(initial=self._workspace, id="switcher"):
                for widget_type in WORKSPACE_WIDGETS.values():
                    yield widget_type(self.state)
        yield Static("", id="statusbar")
        yield Footer()

    def on_mount(self) -> None:
        """Select the initial navigation entry and draw the status bar."""
        self.go(self._workspace)
        self.query_one("#nav", ListView).focus()

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        """Switch workspace when a navigation entry is chosen."""
        name = (event.item.id or "").removeprefix("nav-")
        if name:
            self.go(name)

    def action_goto(self, name: str) -> None:
        """Switch to a workspace by name."""
        self.go(name)

    def go(self, name: str) -> None:
        """Activate a workspace.

        Args:
            name: Workspace key.
        """
        if name not in WORKSPACE_WIDGETS:
            self.notify(f"unknown workspace: {name}", severity="warning")
            return
        self._workspace = name
        self.state.workspace = name
        self.query_one("#switcher", ContentSwitcher).current = name
        for index, key in enumerate(NAV_ORDER):
            if key == name:
                self.query_one("#nav", ListView).index = index
        self.update_status()

    def action_refresh(self) -> None:
        """Refresh the active workspace."""
        widget = self.query_one(f"#{self._workspace}")
        refresh = getattr(widget, "refresh_state", None)
        if callable(refresh):
            refresh()
        self.notify("Refreshed", severity="information")

    def action_help(self) -> None:
        """Show the keyboard reference."""
        from provisioning.tui.screens.modals import TextScreen

        body = "\n".join(
            [
                "d  dashboard        m  media library",
                "p  profiles         u  USB provisioning",
                "x  PXE provisioning h  operation history",
                "s  settings         ctrl+r  refresh workspace",
                "?  this help        q  quit",
                "",
                "USB execution requires the device confirmation token and is",
                "revalidated by the workflow before every destructive step.",
            ]
        )
        self.app.push_screen(TextScreen("Keyboard shortcuts", body))

    def update_status(self) -> None:
        """Render the persistent status bar."""
        state = self.state
        app = state.application
        media = len(app.manifest.records)
        device = state.selected_device or "no device selected"
        text = f"{app.repository.name}  |  {WORKSPACE_LABELS.get(state.workspace, state.workspace)}  |  media {media}  |  {device}"
        self.query_one("#statusbar", Static).update(text)


class ProvisioningApp(App):
    """uGRUB Provisioning Console."""

    TITLE = "uGRUB Provisioning Console"
    SUB_TITLE = "USB and PXE provisioning"
    CSS_PATH = "styles/app.tcss"

    BINDINGS = [Binding("q", "quit", "Quit")]

    def __init__(
        self,
        application: ProvisioningApplication,
        *,
        workspace: str = "dashboard",
        state: UiState | None = None,
        usb_runner=None,  # noqa: ANN001
        usb_probe=None,  # noqa: ANN001
    ) -> None:
        """Create the application.

        Args:
            application: Shared application service.
            workspace: Initial workspace.
            state: Pre-built UI state, used by tests.
            usb_runner: Optional command runner for USB discovery.
            usb_probe: Optional system probe for USB discovery.
        """
        super().__init__()
        self.state = state or UiState.create(application, runner=usb_runner, probe=usb_probe)
        self._initial_workspace = workspace

    def get_default_screen(self) -> Screen:
        """Return the shell screen as the application's default screen."""
        return MainScreen(self.state, self._initial_workspace)

    def on_mount(self) -> None:
        """Show configuration problems after the shell is installed."""
        problems = self.state.application.health()
        if problems:
            self.notify(f"{len(problems)} configuration problem(s); see Settings", severity="warning")
