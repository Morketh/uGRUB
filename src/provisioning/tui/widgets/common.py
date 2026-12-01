"""Small reusable widgets and design primitives."""

from __future__ import annotations

from textual.widgets import Static

STATUS_CLASSES = {
    "available": "status-ok",
    "present": "status-ok",
    "pass": "status-ok",
    "ok": "status-ok",
    "staged": "status-ok",
    "generated": "status-info",
    "configured": "status-info",
    "planned": "status-info",
    "not-staged": "status-warn",
    "unsupported": "status-muted",
    "warn": "status-warn",
    "skip": "status-muted",
    "unknown": "status-muted",
    "failed": "status-bad",
    "fail": "status-bad",
    "missing": "status-bad",
    "running": "status-info",
}


class StatusPill(Static):
    """A status token rendered with a consistent colour class."""

    def set_status(self, status: str, label: str | None = None) -> None:
        """Update the pill text and colour class.

        Args:
            status: Status token such as ``available`` or ``failed``.
            label: Optional display label, defaults to the token.
        """
        for css_class in set(STATUS_CLASSES.values()):
            self.remove_class(css_class)
        self.add_class(STATUS_CLASSES.get(status, "status-muted"))
        self.update(label or status)


class Metric(Static):
    """A single dashboard number with a caption."""

    def __init__(self, caption: str, *, id: str | None = None) -> None:
        """Create a metric tile.

        Args:
            caption: Caption shown under the value.
            id: Optional widget id.
        """
        super().__init__(id=id, classes="metric")
        self._caption = caption
        self._value = "0"
        self.value_text = "0"

    def set_value(self, value: str | int) -> None:
        """Set the displayed value."""
        self._value = str(value)
        self.value_text = self._value
        self.update(f"[b]{self._value}[/b]\n[dim]{self._caption}[/dim]")


class PanelTitle(Static):
    """A section title with consistent spacing."""

    def __init__(self, text: str, *, id: str | None = None) -> None:
        """Create a section title.

        Args:
            text: Title text.
            id: Optional widget id.
        """
        super().__init__(text, id=id, classes="panel-title")


class EmptyState(Static):
    """An honest empty state with an explanation."""

    def __init__(self, message: str, *, id: str | None = None) -> None:
        """Create an empty state.

        Args:
            message: Explanation shown to the operator.
            id: Optional widget id.
        """
        super().__init__(message, id=id, classes="empty-state")
