"""Textual TUI: startup, navigation, workspaces and optional dependency."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from provisioning import cli, tui
from provisioning.api.application import ProvisioningApplication
from provisioning.api.media import MediaService
from provisioning.api.models import OperationRecord
from provisioning.tui.app import ProvisioningApp
from provisioning.tui.screens.modals import ConfirmScreen
from provisioning.tui.state import UiState
from provisioning.tui.widgets.common import Metric
from usb_fixtures import FakeRunner, disk, lsblk_document, partition, system_probe


def build_app(repo_root: Path, tmp_path: Path, *, stage_media: bool = True, debian_iso: Path | None = None, workspace: str = "dashboard") -> ProvisioningApp:
    """Create an app with staged media, a fake USB runner and a temp store."""
    application = ProvisioningApplication(repo_root, tmp_path / "state")
    if stage_media and debian_iso is not None:
        MediaService(application).add(debian_iso, ("usb", "pxe"))
    runner = FakeRunner(
        lsblk_payloads=[
            lsblk_document(
                [
                    disk(name="sdb", size=16 * 1024**3, partitions=[]),
                    disk(
                        name="nvme0n1",
                        size=400 * 1024**3,
                        transport="nvme",
                        removable=False,
                        serial="ROOT",
                        partitions=[partition("nvme0n1", 2, 390 * 1024**3, mounted=["/"])],
                    ),
                ]
            )
        ]
    )
    probe = system_probe(tmp_path)
    state = UiState.create(application, runner=runner, probe=probe, mount_root=str(tmp_path / "mnt"))
    return ProvisioningApp(application, state=state, workspace=workspace)


def run_async(coro) -> object:  # noqa: ANN001
    """Run a coroutine with a fresh event loop."""
    return asyncio.run(coro)


def test_app_starts_and_navigates(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    async def case() -> list[str]:
        app = build_app(repo_root, tmp_path, debian_iso=debian_iso)
        seen: list[str] = []
        async with app.run_test() as pilot:
            await pilot.pause()
            switcher = app.screen.query_one("#switcher")
            for key, _name in (("m", "media"), ("p", "profiles"), ("u", "usb"), ("x", "pxe"), ("h", "history"), ("s", "settings"), ("d", "dashboard")):
                await pilot.press(key)
                await pilot.pause()
                seen.append(switcher.current)
        return seen

    assert run_async(case()) == ["media", "profiles", "usb", "pxe", "history", "settings", "dashboard"]


def test_dashboard_uses_backend_state(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    async def case() -> tuple[str, str]:
        app = build_app(repo_root, tmp_path, debian_iso=debian_iso)
        async with app.run_test() as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            workspace = app.screen.query_one("#dashboard")
            media_metric = workspace.query_one("#metric-media", Metric)
            profiles = workspace.query_one("#metric-profiles", Metric)
            return media_metric.value_text, profiles.value_text

    media_text, profile_text = run_async(case())
    assert "1" in media_text
    assert "1" in profile_text


def test_media_workspace_lists_and_details(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    async def case() -> tuple[int, str]:
        app = build_app(repo_root, tmp_path, debian_iso=debian_iso)
        async with app.run_test() as pilot:
            await pilot.press("m")
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            workspace = app.screen.query_one("#media")
            table = workspace.query_one("#media-table")
            workspace.show_details(str(table.get_row_at(0)[0]))
            await pilot.pause()
            detail = workspace.query_one("#media-detail").content
            return table.row_count, str(detail)

    rows, detail = run_async(case())
    assert rows == 1
    assert "debian-13.3.0-amd64" in detail
    assert "USB" in detail and "PXE" in detail


def test_profiles_workspace_lists_registry(repo_root: Path, tmp_path: Path) -> None:
    async def case() -> int:
        app = build_app(repo_root, tmp_path, stage_media=False)
        async with app.run_test() as pilot:
            await pilot.press("p")
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            return app.screen.query_one("#profiles").query_one("#profile-table").row_count

    assert run_async(case()) == 1


def test_usb_workspace_lists_devices_and_safety(repo_root: Path, tmp_path: Path) -> None:
    async def case() -> tuple[int, str]:
        app = build_app(repo_root, tmp_path, stage_media=False)
        async with app.run_test() as pilot:
            await pilot.press("u")
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            workspace = app.screen.query_one("#usb")
            table = workspace.query_one("#usb-table")
            workspace.state.selected_device = "/dev/sdb"
            workspace._inspect("/dev/sdb")
            await app.workers.wait_for_complete()
            await pilot.pause()
            return table.row_count, str(workspace.query_one("#usb-detail").content)

    rows, detail = run_async(case())
    assert rows == 2
    assert "safety: PASS" in detail
    assert "/dev/sdb" in detail


def test_usb_plan_preview_marks_destructive_steps(repo_root: Path, tmp_path: Path) -> None:
    async def case() -> str:
        app = build_app(repo_root, tmp_path, stage_media=False)
        async with app.run_test() as pilot:
            await pilot.press("u")
            await pilot.pause()
            await app.workers.wait_for_complete()
            workspace = app.screen.query_one("#usb")
            workspace.state.selected_device = "/dev/sdb"
            workspace._plan_device("/dev/sdb")
            await app.workers.wait_for_complete()
            await pilot.pause()
            return str(workspace.query_one("#usb-plan").content)

    text = run_async(case())
    assert "DESTRUCTIVE" in text
    assert "fdisk" in text


def test_pxe_workspace_reports_artifacts_and_services(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    async def case() -> tuple[str, int, int]:
        app = build_app(repo_root, tmp_path, debian_iso=debian_iso)
        async with app.run_test() as pilot:
            await pilot.press("x")
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            workspace = app.screen.query_one("#pxe")
            overview = str(workspace.query_one("#pxe-overview").content)
            bootloaders = workspace.query_one("#bootloader-table").row_count
            services = workspace.query_one("#service-table").row_count
            return overview, bootloaders, services

    overview, bootloaders, services = run_async(case())
    assert "192.168.2.104:8080" in overview
    assert bootloaders == 5
    assert services == 3


def test_pxe_diagnostics_surface_missing_loaders(repo_root: Path, tmp_path: Path) -> None:
    async def case() -> str:
        app = build_app(repo_root, tmp_path, stage_media=False)
        async with app.run_test() as pilot:
            await pilot.press("x")
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            table = app.screen.query_one("#pxe").query_one("#diagnostic-table")
            rows = [str(table.get_row_at(index)) for index in range(table.row_count)]
            return "\n".join(rows)

    text = run_async(case())
    assert "loader-uefi" in text
    assert "fail" in text


def test_history_workspace_shows_recorded_operations(repo_root: Path, tmp_path: Path) -> None:
    async def case() -> tuple[int, str]:
        app = build_app(repo_root, tmp_path, stage_media=False)
        app.state.application.history.append(
            OperationRecord(operation_id="op-1", kind="pxe.plan", status="ok", started="2026-01-01T00:00:00+00:00", target="pxe", summary="generated artifacts")
        )
        async with app.run_test() as pilot:
            await pilot.press("h")
            await pilot.pause()
            workspace = app.screen.query_one("#history")
            workspace.refresh_state()
            await pilot.pause()
            table = workspace.query_one("#history-table")
            return table.row_count, str(table.get_row_at(0))

    rows, first = run_async(case())
    assert rows == 1
    assert "pxe.plan" in first


def test_settings_workspace_shows_configuration(repo_root: Path, tmp_path: Path) -> None:
    async def case() -> str:
        app = build_app(repo_root, tmp_path, stage_media=False)
        async with app.run_test() as pilot:
            await pilot.press("s")
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            return str(app.screen.query_one("#settings").query_one("#settings-body").content)

    text = run_async(case())
    assert "config/pxe.toml" in text
    assert "configuration is valid" in text


def test_authorization_modal_requires_exact_token(repo_root: Path, tmp_path: Path) -> None:
    async def case() -> tuple[bool, bool]:
        app = build_app(repo_root, tmp_path, stage_media=False)
        results: list[bool] = []
        async with app.run_test() as pilot:
            app.push_screen(ConfirmScreen("Authorize /dev/sdb", "destroy", "ultrafit-16g-abcdef"), results.append)
            await pilot.pause()
            from textual.widgets import Button

            modal = app.screen
            modal.query_one("#challenge").value = "wrong"
            modal.query_one("#confirm", Button).press()
            await pilot.pause()
            still_open_after_wrong = isinstance(app.screen, ConfirmScreen)
            modal.query_one("#challenge").value = "ultrafit-16g-abcdef"
            modal.query_one("#confirm", Button).press()
            await pilot.pause()
            return still_open_after_wrong, results == [True]

    wrong_kept_open, accepted = run_async(case())
    assert wrong_kept_open is True
    assert accepted is True


def test_tui_command_reports_missing_dependency(monkeypatch, repo_root: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    monkeypatch.setattr(tui, "TEXTUAL_AVAILABLE", False)
    code = cli.main(["--repo", str(repo_root), "--root", str(tmp_path / "state"), "tui"])
    captured = capsys.readouterr()
    assert code == 1
    assert "pdm install -G tui" in captured.err


def test_tui_help_lists_workspace_option(repo_root: Path, capsys) -> None:  # noqa: ANN001
    with pytest.raises(SystemExit):
        cli.main(["tui", "--help"])
    out = capsys.readouterr().out
    assert "--workspace" in out
    assert "pxe" in out


def test_launch_requires_textual(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(tui, "TEXTUAL_AVAILABLE", False)
    with pytest.raises(RuntimeError, match="pdm install -G tui"):
        tui.launch(None)  # type: ignore[arg-type]
