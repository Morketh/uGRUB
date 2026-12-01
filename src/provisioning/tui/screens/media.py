"""Media library workspace."""

from __future__ import annotations

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, DataTable, Static

from provisioning.api.models import MediaView
from provisioning.errors import ProvisioningError
from provisioning.tui.screens.modals import PromptScreen, TextScreen
from provisioning.tui.state import UiState
from provisioning.tui.widgets.common import PanelTitle


class MediaWorkspace(Vertical):
    """Unified media inventory with shared classification and staging services."""

    def __init__(self, state: UiState) -> None:
        """Create the workspace.

        Args:
            state: Shared UI state.
        """
        super().__init__(id="media")
        self.state = state

    def compose(self) -> ComposeResult:
        """Build the workspace."""
        with Horizontal(id="toolbar"):
            yield Button("Refresh", id="refresh", variant="primary")
            yield Button("Inspect ISO", id="inspect")
            yield Button("Add to USB", id="add-usb")
            yield Button("Add to PXE", id="add-pxe")
            yield Button("Remove", id="remove", variant="error")
            yield Button("Validate", id="validate")
        with Horizontal():
            with Vertical(classes="detail"):
                yield PanelTitle("Registered media")
                yield DataTable(id="media-table", zebra_stripes=True)
            with Vertical(classes="detail"):
                yield PanelTitle("Details")
                yield Static("Select a media record.", id="media-detail")

    def on_mount(self) -> None:
        """Configure the table and load media."""
        table = self.query_one("#media-table", DataTable)
        table.add_columns("media id", "category", "family", "USB", "PXE", "firmware")
        table.cursor_type = "row"
        self.refresh_state()

    def refresh_state(self) -> None:
        """Reload media from the manifest."""
        self._load()

    @work(thread=True, exclusive=True)
    def _load(self) -> None:
        """Read media off the UI thread."""
        try:
            views = self.state.media.views()
            problems = self.state.media.validate()
        except ProvisioningError as exc:
            views, problems = [], [str(exc)]
        self.app.call_from_thread(self._apply, views, problems)

    def _apply(self, views: list[MediaView], problems: list[str]) -> None:
        """Render media rows and validation problems."""
        table = self.query_one("#media-table", DataTable)
        table.clear()
        for view in views:
            table.add_row(
                view.media_id,
                view.category,
                view.family,
                view.target("usb").status,
                view.target("pxe").status,
                view.firmware,
                key=view.media_id,
            )
        if problems:
            self.notify(f"{len(problems)} validation problem(s)", severity="warning")

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """Show details for the selected record."""
        media_id = str(event.row_key.value or "")
        if media_id:
            self.show_details(media_id)

    def show_details(self, media_id: str) -> None:
        """Render the detail pane for a media id."""
        self.state.selected_media = media_id
        try:
            view = self.state.media.get(media_id)
        except ProvisioningError as exc:
            self.query_one("#media-detail", Static).update(str(exc))
            return
        lines = [
            f"[b]{view.name}[/b]  ({view.media_id})",
            f"category      {view.category}",
            f"family        {view.family}",
            f"distro        {view.distro} {view.version} ({view.arch})",
            f"handler       {view.handler}",
            f"firmware      {view.firmware}",
            f"iso           {view.iso_filename}  {view.iso_size / 1024**3:.2f} GiB",
            f"sha256        {view.sha256[:32] or 'not recorded'}",
            f"profiles      {', '.join(view.profiles) or 'none'}",
            "",
            f"USB           {view.target('usb').status}  {view.target('usb').detail}",
            f"PXE           {view.target('pxe').status}  {view.target('pxe').detail}",
            f"PXE staging   {view.pxe_iso_mode}" + (f"  source {view.source_iso}" if view.source_iso else ""),
        ]
        lines.extend(f"note          {note}" for note in view.notes)
        self.query_one("#media-detail", Static).update("\n".join(lines))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Handle toolbar actions."""
        handler = {
            "refresh": self._on_refresh,
            "validate": self._on_validate,
            "inspect": self._on_inspect,
            "add-usb": self._on_add_usb,
            "add-pxe": self._on_add_pxe,
            "remove": self._on_remove,
        }.get(event.button.id or "")
        if handler:
            handler()

    def _on_refresh(self) -> None:
        self.refresh_state()

    def _on_validate(self) -> None:
        problems = self.state.media.validate()
        body = "\n".join(problems) if problems else "Manifest validation passed."
        self.app.push_screen(TextScreen("Media validation", body))

    def _on_inspect(self) -> None:
        def handle(values: dict[str, str] | None) -> None:
            if not values or not values.get("iso"):
                return
            self._inspect_iso(values["iso"])

        self.app.push_screen(PromptScreen("Inspect ISO", [("iso", "/path/to/image.iso")]), handle)

    @work(thread=True, exclusive=True)
    def _inspect_iso(self, iso_path: str) -> None:
        """Inspect an image in the background."""
        from pathlib import Path

        try:
            result = self.state.media.inspect(Path(iso_path))
        except ProvisioningError as exc:
            self.app.call_from_thread(self.notify, str(exc), severity="error")
            return
        meta = result.metadata
        body = "\n".join(
            [
                f"volume id   {result.volume_id}",
                f"size        {result.size_bytes / 1024**3:.2f} GiB",
                f"family      {meta.family}",
                f"distro      {meta.distro} {meta.version} ({meta.arch})",
                f"category    {meta.category}",
                f"handler     {meta.handler}",
                f"firmware    BIOS={meta.bios} UEFI={meta.uefi}",
                f"deployable  {result.deployable}",
                "",
                "payloads:",
                *(f"  {role:8s} {path}" for role, path in sorted(result.payloads.items())),
                "",
                "notes:",
                *(f"  {note}" for note in meta.notes),
            ]
        )
        self.app.call_from_thread(self.app.push_screen, TextScreen("ISO inspection", body))

    def _on_add_usb(self) -> None:
        self._add_with_target("usb")

    def _on_add_pxe(self) -> None:
        self._add_with_target("pxe")

    def _add_with_target(self, target: str) -> None:
        def handle(values: dict[str, str] | None) -> None:
            if not values or not values.get("iso"):
                return
            self._add_media(values["iso"], target)

        self.app.push_screen(PromptScreen(f"Add media to {target.upper()}", [("iso", "/path/to/image.iso")]), handle)

    @work(thread=True, exclusive=True)
    def _add_media(self, iso_path: str, target: str) -> None:
        """Stage media in the background."""
        from pathlib import Path

        try:
            result = self.state.media.add(Path(iso_path), (target,))
        except ProvisioningError as exc:
            self.app.call_from_thread(self.notify, str(exc), severity="error")
            return
        self.app.call_from_thread(self.notify, f"staged {result.media_id} for {target}", severity="information")
        self.app.call_from_thread(self.refresh_state)

    def _on_remove(self) -> None:
        media_id = self.state.selected_media
        if not media_id:
            self.notify("Select a media record first", severity="warning")
            return

        def handle(values: dict[str, str] | None) -> None:
            del values
            try:
                targets = tuple(view.target for view in self.state.media.get(media_id).targets if view.staged)
                if not targets:
                    self.notify("That media is not staged anywhere", severity="warning")
                    return
                self.state.media.remove(media_id, targets)
            except ProvisioningError as exc:
                self.notify(str(exc), severity="error")
                return
            self.notify(f"removed {media_id} from {', '.join(targets)}", severity="information")
            self.refresh_state()

        self.app.push_screen(PromptScreen("Remove media", [("confirm", f"type {media_id} to confirm")]), handle)
