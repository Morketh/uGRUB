"""Modal screens: text preview, prompts and destructive confirmation."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static


class TextScreen(ModalScreen[str | None]):
    """Show read-only text with a close button."""

    BINDINGS = [("escape", "dismiss_text", "Close")]

    def __init__(self, title: str, body: str) -> None:
        """Create a text modal.

        Args:
            title: Modal title.
            body: Text to display.
        """
        super().__init__()
        self._title = title
        self._body = body

    def compose(self) -> ComposeResult:
        """Build the modal."""
        with Vertical(classes="modal"):
            yield Static(self._title, classes="panel-title")
            with VerticalScroll():
                yield Static(self._body)
            yield Button("Close", id="close", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Close the modal."""
        if event.button.id == "close":
            self.dismiss(None)

    def action_dismiss_text(self) -> None:
        """Close on escape."""
        self.dismiss(None)


class PromptScreen(ModalScreen[dict[str, str] | None]):
    """Collect one or more text values."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, title: str, fields: list[tuple[str, str]], *, submit_label: str = "Continue") -> None:
        """Create a prompt modal.

        Args:
            title: Modal title.
            fields: (key, placeholder) pairs rendered as inputs in order.
            submit_label: Label for the submit button.
        """
        super().__init__()
        self._title = title
        self._fields = fields
        self._submit_label = submit_label

    def compose(self) -> ComposeResult:
        """Build the modal."""
        with Vertical(classes="modal"):
            yield Static(self._title, classes="panel-title")
            for key, placeholder in self._fields:
                yield Label(key)
                yield Input(placeholder=placeholder, id=f"field-{key}")
            with Horizontal():
                yield Button(self._submit_label, id="submit", variant="primary")
                yield Button("Cancel", id="cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Submit or cancel."""
        if event.button.id == "cancel":
            self.dismiss(None)
            return
        values: dict[str, str] = {}
        for key, _placeholder in self._fields:
            values[key] = self.query_one(f"#field-{key}", Input).value.strip()
        self.dismiss(values)

    def action_cancel(self) -> None:
        """Cancel on escape."""
        self.dismiss(None)


class ConfirmScreen(ModalScreen[bool]):
    """Destructive confirmation that requires a typed challenge."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, title: str, body: str, challenge: str) -> None:
        """Create a confirmation modal.

        Args:
            title: Modal title.
            body: Description of what will be destroyed.
            challenge: Exact token the operator must type.
        """
        super().__init__()
        self._title = title
        self._body = body
        self._challenge = challenge

    def compose(self) -> ComposeResult:
        """Build the modal."""
        with Vertical(classes="modal"):
            yield Static(self._title, classes="panel-title")
            yield Static(self._body)
            yield Label(f"Type {self._challenge} to confirm:")
            yield Input(placeholder=self._challenge, id="challenge")
            with Horizontal():
                yield Button("Authorize", id="confirm", variant="error")
                yield Button("Cancel", id="cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Validate the typed challenge."""
        if event.button.id == "cancel":
            self.dismiss(False)
            return
        typed = self.query_one("#challenge", Input).value.strip()
        if typed != self._challenge:
            self.notify("Confirmation token did not match", severity="error")
            return
        self.dismiss(True)

    def action_cancel(self) -> None:
        """Cancel on escape."""
        self.dismiss(False)
