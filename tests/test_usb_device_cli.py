"""CLI guard rails for physical USB provisioning."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from provisioning import cli
from provisioning.cli import EXIT_INVALID, EXIT_OK, main
from usb_fixtures import FakeRunner, disk, lsblk_document, partition, system_probe

SAFE_DISK = disk(name="sdb", size=16 * 1024**3, partitions=[])
ROOT_DISK = disk(
    name="nvme0n1",
    size=400 * 1024**3,
    transport="nvme",
    removable=False,
    serial="NVME-ROOT",
    partitions=[partition("nvme0n1", 2, 390 * 1024**3, filesystem="ext4", mounted=["/"])],
)


def patch_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payload: dict) -> FakeRunner:  # noqa: ANN001
    runner = FakeRunner(lsblk_payloads=[payload])
    probe = system_probe(tmp_path)
    monkeypatch.setattr(cli, "SubprocessRunner", lambda: runner)
    monkeypatch.setattr(cli, "SystemProbe", lambda: probe)
    return runner


def run(argv: list[str], capsys) -> tuple[int, str, str]:  # noqa: ANN001
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_usb_discover_reports_devices(repo_root: Path, tmp_path: Path, monkeypatch, capsys) -> None:  # noqa: ANN001
    patch_runtime(monkeypatch, tmp_path, lsblk_document([SAFE_DISK]))
    code, out, _ = run(["--repo", str(repo_root), "--root", str(tmp_path / "state"), "provision", "usb-discover"], capsys)
    assert code == EXIT_OK
    assert "/dev/sdb" in out
    assert "eligible" in out


def test_usb_discover_json(repo_root: Path, tmp_path: Path, monkeypatch, capsys) -> None:  # noqa: ANN001
    patch_runtime(monkeypatch, tmp_path, lsblk_document([SAFE_DISK]))
    code, out, _ = run(["--repo", str(repo_root), "--root", str(tmp_path / "state"), "provision", "usb-discover", "--json"], capsys)
    assert code == EXIT_OK
    payload = json.loads(out)
    assert payload[0]["path"] == "/dev/sdb"
    assert payload[0]["confirmation_token"]


def test_usb_inspect_refuses_system_disk(repo_root: Path, tmp_path: Path, monkeypatch, capsys) -> None:  # noqa: ANN001
    patch_runtime(monkeypatch, tmp_path, lsblk_document([ROOT_DISK]))
    code, out, err = run(["--repo", str(repo_root), "--root", str(tmp_path / "state"), "provision", "usb-inspect", "--device", "/dev/nvme0n1"], capsys)
    assert code == EXIT_INVALID
    assert "REFUSED" in out
    assert "mounted system filesystem" in out


def test_usb_plan_is_read_only(repo_root: Path, tmp_path: Path, monkeypatch, capsys) -> None:  # noqa: ANN001
    runner = patch_runtime(monkeypatch, tmp_path, lsblk_document([SAFE_DISK]))
    code, out, _ = run(["--repo", str(repo_root), "--root", str(tmp_path / "state"), "provision", "usb-plan", "--device", "/dev/sdb"], capsys)
    assert code == EXIT_OK
    assert "DESTRUCTIVE" in out
    assert "dry run" in out
    assert runner.commands() == ["lsblk"]


def test_usb_plan_refuses_unsafe_device(repo_root: Path, tmp_path: Path, monkeypatch, capsys) -> None:  # noqa: ANN001
    patch_runtime(monkeypatch, tmp_path, lsblk_document([ROOT_DISK]))
    code, _, err = run(["--repo", str(repo_root), "--root", str(tmp_path / "state"), "provision", "usb-plan", "--device", "/dev/nvme0n1"], capsys)
    assert code == EXIT_INVALID
    assert "REFUSED" in err


def test_deploy_without_execute_only_plans(repo_root: Path, tmp_path: Path, monkeypatch, capsys) -> None:  # noqa: ANN001
    runner = patch_runtime(monkeypatch, tmp_path, lsblk_document([SAFE_DISK]))
    code, out, _ = run(["--repo", str(repo_root), "--root", str(tmp_path / "state"), "provision", "deploy", "--target", "usb", "--device", "/dev/sdb"], capsys)
    assert code == EXIT_OK
    assert "no device was modified" in out
    assert runner.commands() == ["lsblk"]


def test_yes_alone_is_not_a_flag(repo_root: Path, tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    patch_runtime(monkeypatch, tmp_path, lsblk_document([SAFE_DISK]))
    with pytest.raises(SystemExit) as excinfo:
        main(["--repo", str(repo_root), "--root", str(tmp_path / "state"), "provision", "deploy", "--target", "usb", "--device", "/dev/sdb", "--yes"])
    assert excinfo.value.code == 2


def test_execute_without_terminal_and_token_is_refused(repo_root: Path, tmp_path: Path, monkeypatch, capsys) -> None:  # noqa: ANN001
    runner = patch_runtime(monkeypatch, tmp_path, lsblk_document([SAFE_DISK]))
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(""))
    code, _, err = run(
        ["--repo", str(repo_root), "--root", str(tmp_path / "state"), "provision", "deploy", "--target", "usb", "--device", "/dev/sdb", "--execute"],
        capsys,
    )
    assert code == EXIT_INVALID
    assert "interactive terminal" in err
    assert "fdisk" not in runner.commands()


def test_execute_with_wrong_token_is_refused(repo_root: Path, tmp_path: Path, monkeypatch, capsys) -> None:  # noqa: ANN001
    runner = patch_runtime(monkeypatch, tmp_path, lsblk_document([SAFE_DISK]))
    code, _, err = run(
        [
            "--repo",
            str(repo_root),
            "--root",
            str(tmp_path / "state"),
            "provision",
            "deploy",
            "--target",
            "usb",
            "--device",
            "/dev/sdb",
            "--execute",
            "--confirm",
            "nope",
        ],
        capsys,
    )
    assert code == EXIT_INVALID
    assert "token mismatch" in err
    assert "fdisk" not in runner.commands()


def test_allow_non_removable_cannot_bypass_system_disk(repo_root: Path, tmp_path: Path, monkeypatch, capsys) -> None:  # noqa: ANN001
    runner = patch_runtime(monkeypatch, tmp_path, lsblk_document([ROOT_DISK]))
    code, _, err = run(
        [
            "--repo",
            str(repo_root),
            "--root",
            str(tmp_path / "state"),
            "provision",
            "deploy",
            "--target",
            "usb",
            "--device",
            "/dev/nvme0n1",
            "--allow-non-removable",
            "--execute",
            "--confirm",
            "anything",
        ],
        capsys,
    )
    assert code == EXIT_INVALID
    assert "mounted system filesystem" in err
    assert "fdisk" not in runner.commands()
