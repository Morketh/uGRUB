"""Operation history workspace."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, DataTable, Static

from provisioning.tui.state import UiState
from provisioning.tui.widgets.common import PanelTitle


class HistoryWorkspace(Vertical):
    """Operation history read from the shared JSONL store."""

    def __init__(self, state: UiState) -> None:
        """Create the workspace.

        Args:
            state: Shared UI state.
        """
        super().__init__(id="history")
        self.state = state

    def compose(self) -> ComposeResult:
        """Build the workspace."""
        with Horizontal(id="toolbar"):
            yield Button("Refresh", id="refresh", variant="primary")
        with Horizontal():
            with Vertical(classes="detail"):
                yield PanelTitle("Operations")
                yield DataTable(id="history-table", zebra_stripes=True)
            with Vertical(classes="detail"):
                yield PanelTitle("Details")
                yield Static("Select an operation.", id="history-detail")

    def on_mount(self) -> None:
        """Configure the table and load history."""
        table = self.query_one("#history-table", DataTable)
        table.add_columns("started", "kind", "target", "status", "device", "summary")
        table.cursor_type = "row"
        self.refresh_state()

    def refresh_state(self) -> None:
        """Reload history from disk."""
        table = self.query_one("#history-table", DataTable)
        table.clear()
        for record in self.state.application.history.list(limit=200):
            table.add_row(record.started[11:19] or record.started, record.kind, record.target or "-", record.status, record.device or "-", record.summary[:60])

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Refresh on request."""
        if event.button.id == "refresh":
            self.refresh_state()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """Show operation details."""
        index = event.cursor_row
        records = self.state.application.history.list(limit=200)
        if index >= len(records):
            return
        record = records[index]
        lines = [
            f"[b]{record.kind}[/b]  {record.operation_id}",
            f"target      {record.target or '-'}",
            f"status      {record.status}",
            f"started     {record.started}",
            f"finished    {record.finished or '-'}",
            f"device      {record.device or '-'}",
            f"media       {', '.join(record.media) or '-'}",
            f"profile     {record.profile or '-'}",
            f"summary     {record.summary}",
        ]
        if record.steps:
            lines.extend(["", "steps:", *(f"  {step}" for step in record.steps)])
        if record.problems:
            lines.extend(["", "problems:", *(f"  {problem}" for problem in record.problems)])
        self.query_one("#history-detail", Static).update("\n".join(lines))
