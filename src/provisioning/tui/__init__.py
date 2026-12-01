"""Textual TUI for the provisioning console.

Textual is an optional dependency: importing this package must fail with a clear
message when it is missing, while the CLI and API keep working.
"""

from __future__ import annotations

TEXTUAL_AVAILABLE = False
IMPORT_ERROR = ""

try:  # pragma: no cover - exercised by the dedicated test
    import textual  # noqa: F401
except ModuleNotFoundError as exc:  # pragma: no cover - environment dependent
    IMPORT_ERROR = str(exc)
else:
    TEXTUAL_AVAILABLE = True

INSTALL_HINT = "The Textual interface is not installed. Install it with: pdm install -G tui  (or pip install 'ugrub-provisioning[tui]')"


def launch(application, workspace: str = "dashboard") -> int:  # noqa: ANN001
    """Run the TUI.

    Args:
        application: Shared :class:`~provisioning.api.application.ProvisioningApplication`.
        workspace: Initial workspace name.

    Returns:
        Process exit code.

    Raises:
        RuntimeError: If Textual is not installed.
    """
    if not TEXTUAL_AVAILABLE:
        raise RuntimeError(INSTALL_HINT)
    from provisioning.tui.app import ProvisioningApp

    app = ProvisioningApp(application, workspace=workspace)
    app.run()
    return 0
