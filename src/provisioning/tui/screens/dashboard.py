"""Dashboard workspace."""

from __future__ import annotations

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import DataTable, Static, Tree

from provisioning.api.models import DashboardView
from provisioning.tui.state import UiState
from provisioning.tui.widgets.common import Metric, PanelTitle


class DashboardWorkspace(Vertical):
    """Aggregated state of media, profiles and both deployment targets."""

    def __init__(self, state: UiState) -> None:
        """Create the dashboard.

        Args:
            state: Shared UI state.
        """
        super().__init__(id="dashboard")
        self.state = state

    def compose(self) -> ComposeResult:
        """Build the dashboard layout."""
        with Horizontal(classes="metric-row"):
            yield Metric("media records", id="metric-media")
            yield Metric("profiles", id="metric-profiles")
            yield Metric("USB devices eligible", id="metric-usb")
            yield Metric("PXE media staged", id="metric-pxe")
        with Horizontal():
            with Vertical(classes="detail"):
                yield PanelTitle("Media by category")
                yield Tree("categories", id="category-tree")
            with Vertical(classes="detail"):
                yield PanelTitle("Recent operations")
                yield DataTable(id="ops-table", zebra_stripes=True)
        with Vertical(classes="detail"):
            yield PanelTitle("Warnings")
            yield Static("Loading...", id="warnings")

    def on_mount(self) -> None:
        """Populate the dashboard on first show."""
        table = self.query_one("#ops-table", DataTable)
        table.add_columns("started", "kind", "target", "status", "summary")
        self.refresh_state()

    def refresh_state(self) -> None:
        """Recompute the dashboard from the backends."""
        self._load()

    @work(thread=True, exclusive=True)
    def _load(self) -> None:
        """Collect dashboard state off the UI thread."""
        data = self.state.application.dashboard()
        self.app.call_from_thread(self._apply, data)

    def _apply(self, data: DashboardView) -> None:
        """Render a collected dashboard view."""
        self.query_one("#metric-media", Metric).set_value(data.media_total)
        self.query_one("#metric-profiles", Metric).set_value(data.profiles_total)
        self.query_one("#metric-usb", Metric).set_value(f"{data.usb_eligible}/{len(data.usb_devices)}")
        pxe_media = data.pxe.media_count if data.pxe else 0
        self.query_one("#metric-pxe", Metric).set_value(pxe_media)

        tree = self.query_one("#category-tree", Tree)
        tree.clear()
        root = tree.root
        if not data.media_by_category:
            root.add_leaf("no media registered")
        for category, count in sorted(data.media_by_category.items()):
            root.add_leaf(f"{category}: {count}", data={"category": category})
        root.expand()

        table = self.query_one("#ops-table", DataTable)
        table.clear()
        for record in data.recent_operations[:12]:
            table.add_row(record.started[11:19] or record.started, record.kind, record.target or "-", record.status, record.summary[:60])

        warnings = list(data.warnings)
        if data.usb_error:
            warnings.append(f"USB discovery failed: {data.usb_error}")
        warnings.extend(data.menu_validation[:4])
        if warnings:
            self.query_one("#warnings", Static).update("\n".join(f"- {item}" for item in warnings))
        else:
            self.query_one("#warnings", Static).update("No warnings.")
