"""USB provisioning workspace."""

from __future__ import annotations

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, DataTable, Static

from provisioning.api.models import DeploymentPlanView, UsbDeviceView
from provisioning.errors import ProvisioningError
from provisioning.tui.screens.modals import ConfirmScreen, TextScreen
from provisioning.tui.state import UiState
from provisioning.tui.widgets.common import PanelTitle


class UsbWorkspace(Vertical):
    """Device discovery, inspection, planning and gated authorization."""

    def __init__(self, state: UiState) -> None:
        """Create the workspace.

        Args:
            state: Shared UI state.
        """
        super().__init__(id="usb")
        self.state = state
        self._plan: DeploymentPlanView | None = None

    def compose(self) -> ComposeResult:
        """Build the workspace."""
        with Horizontal(id="toolbar"):
            yield Button("Rescan devices", id="rescan", variant="primary")
            yield Button("Inspect", id="inspect")
            yield Button("Build plan", id="plan")
            yield Button("Authorize and execute", id="execute", variant="error")
        with Horizontal():
            with Vertical(classes="detail"):
                yield PanelTitle("Block devices (read-only)")
                yield DataTable(id="usb-table", zebra_stripes=True)
            with VerticalScroll(classes="detail"):
                yield PanelTitle("Device and plan")
                yield Static("Select a device to inspect it.", id="usb-detail")
        with VerticalScroll(classes="detail"):
            yield PanelTitle("Destructive plan")
            yield Static("No plan built yet.", id="usb-plan")

    def on_mount(self) -> None:
        """Configure the table and run discovery."""
        table = self.query_one("#usb-table", DataTable)
        table.add_columns("device", "size", "transport", "removable", "eligible", "identity")
        table.cursor_type = "row"
        self.refresh_state()

    def refresh_state(self) -> None:
        """Re-run discovery."""
        self._discover()

    @work(thread=True, exclusive=True)
    def _discover(self) -> None:
        """Discover devices off the UI thread."""
        views, error = self.state.usb.discover()
        self.app.call_from_thread(self._apply_devices, views, error)

    def _apply_devices(self, views: list[UsbDeviceView], error: str) -> None:
        """Render discovered devices."""
        table = self.query_one("#usb-table", DataTable)
        table.clear()
        for view in views:
            table.add_row(
                view.path,
                f"{view.size_gib:.1f} GiB",
                view.transport or "-",
                "yes" if view.removable else "no",
                "yes" if view.eligible else "no",
                view.identity_line,
                key=view.path,
            )
        if error:
            self.query_one("#usb-detail", Static).update(f"Discovery failed: {error}")
        elif not views:
            self.query_one("#usb-detail", Static).update("No block devices were reported by lsblk.")

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """Inspect the selected device."""
        device = str(event.row_key.value or "")
        if device:
            self.state.selected_device = device
            self._inspect(device)

    @work(thread=True, exclusive=True)
    def _inspect(self, device: str) -> None:
        """Inspect a device off the UI thread."""
        try:
            view = self.state.usb.inspect(device)
        except ProvisioningError as exc:
            self.app.call_from_thread(self.notify, str(exc), severity="error")
            return
        self.app.call_from_thread(self._apply_detail, view)

    def _apply_detail(self, view: UsbDeviceView) -> None:
        """Render device identity, partitions and safety report."""
        lines = [
            f"[b]{view.path}[/b]  {view.identity_line}",
            f"sysfs        {view.sysfs}",
            f"major/minor  {view.major_minor}",
            f"serial       {view.serial or 'none'}",
            f"wwn          {view.wwn or 'none'}",
            f"transport    {view.transport or 'unknown'}   removable={view.removable}   read-only={view.read_only}",
            f"partition    {view.partition_table or 'none'}",
            f"token        {view.token}",
            "",
            "partitions:",
        ]
        if view.partitions:
            lines.extend(f"  {part.path:14s} {part.size_gib:7.2f} GiB {part.filesystem:6s} {part.label:9s} {part.uuid}" for part in view.partitions)
        else:
            lines.append("  none")
        lines.extend(["", f"safety: {'PASS' if view.eligible else 'REFUSED'}"])
        lines.extend(f"  blocked: {problem}" for problem in view.blocked_by)
        self.query_one("#usb-detail", Static).update("\n".join(lines))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Handle toolbar actions."""
        if event.button.id == "rescan":
            self.refresh_state()
        elif event.button.id == "inspect":
            self._inspect_selected()
        elif event.button.id == "plan":
            self._build_plan()
        elif event.button.id == "execute":
            self._authorize()

    def _inspect_selected(self) -> None:
        if not self.state.selected_device:
            self.notify("Select a device first", severity="warning")
            return
        self._inspect(self.state.selected_device)

    def _build_plan(self) -> None:
        device = self.state.selected_device
        if not device:
            self.notify("Select a device first", severity="warning")
            return
        self._plan_device(device)

    @work(thread=True, exclusive=True)
    def _plan_device(self, device: str) -> None:
        """Build the destructive plan off the UI thread."""
        try:
            plan = self.state.usb.plan(device)
        except ProvisioningError as exc:
            self.app.call_from_thread(self.notify, str(exc), severity="error")
            return
        self.app.call_from_thread(self._apply_plan, plan)

    def _apply_plan(self, plan: DeploymentPlanView) -> None:
        """Render the plan."""
        self._plan = plan
        lines = [f"device {plan.device}   mount root {plan.mount_root}   token {plan.token}", ""]
        for step in plan.steps:
            marker = "DESTRUCTIVE" if step.destructive else "step       "
            lines.append(f"{step.index:2d}. {marker} {step.description}")
            if step.argv:
                lines.append(f"    {' '.join(step.argv)}")
        lines.extend(f"warning: {warning}" for warning in plan.warnings)
        lines.extend(f"problem: {problem}" for problem in plan.problems)
        self.query_one("#usb-plan", Static).update("\n".join(lines))
        self.notify("Plan ready; authorization still requires the device token", severity="information")

    def _authorize(self) -> None:
        plan = self._plan
        if plan is None:
            self.notify("Build a plan first", severity="warning")
            return
        if plan.problems:
            self.app.push_screen(TextScreen("Device is not eligible", "\n".join(plan.problems)))
            return
        body = "\n".join(
            [
                f"This will destroy {plan.device} and create:",
                "  EFI        300 MiB FAT32",
                "  SHARED     500 MiB ext4",
                "  MULTIBOOT  remaining ext4",
                "",
                f"mount root {plan.mount_root}",
            ]
        )

        def confirmed(result: bool | None) -> None:
            if not result:
                self.notify("Authorization cancelled", severity="warning")
                return
            self._execute(plan.device, plan.token)

        self.app.push_screen(ConfirmScreen(f"Authorize {plan.device}", body, plan.token), confirmed)

    @work(thread=True, exclusive=True)
    def _execute(self, device: str, token: str) -> None:
        """Execute through the shared service, which revalidates everything."""
        try:
            outcome = self.state.usb.execute(device, token)
        except ProvisioningError as exc:
            self.app.call_from_thread(self._report_failure, str(exc))
            return
        self.app.call_from_thread(self.notify, f"USB media prepared on {outcome.get('device')}", severity="information")
        self.app.call_from_thread(self.refresh_state)

    def _report_failure(self, message: str) -> None:
        """Show a recovery report for a failed execution."""
        self.app.push_screen(TextScreen("USB provisioning stopped", message))
        self.app.notify("USB execution failed; see the recovery report", severity="error")
