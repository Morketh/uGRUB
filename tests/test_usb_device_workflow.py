"""Workflow planning, authorization and gated execution."""

from __future__ import annotations

from pathlib import Path

import pytest

from provisioning.deployment.usb_device.model import GIB
from provisioning.deployment.usb_device.runner import CommandResult
from provisioning.deployment.usb_device.workflow import (
    AuthorizationError,
    IdentityChangedError,
    UnsafeDeviceError,
    UsbWorkflow,
    WorkflowFailure,
)
from usb_fixtures import FakeRunner, disk, lsblk_document, partition, staged_tree, system_probe

EFI_UUID = "AAAA-1111"
MULTIBOOT_UUID = "BBBB-2222"


def fresh_disk() -> dict:
    return disk(name="sdb", size=16 * GIB, partitions=[])


def formatted_disk(serial: str = "0123456789ABCDEF") -> dict:
    return disk(
        name="sdb",
        size=16 * GIB,
        serial=serial,
        partitions=[
            partition("sdb", 1, 300 * 1024**2, filesystem="vfat", label="EFI", uuid=EFI_UUID),
            partition("sdb", 2, 500 * 1024**2, filesystem="ext4", label="SHARED", uuid="CCCC-3333"),
            partition("sdb", 3, 15 * GIB, filesystem="ext4", label="MULTIBOOT", uuid=MULTIBOOT_UUID),
        ],
    )


BLKID = {
    "/dev/sdb1": f"DEVNAME=/dev/sdb1\nUUID={EFI_UUID}\nTYPE=vfat\nLABEL=EFI\n",
    "/dev/sdb2": "DEVNAME=/dev/sdb2\nUUID=CCCC-3333\nTYPE=ext4\nLABEL=SHARED\n",
    "/dev/sdb3": f"DEVNAME=/dev/sdb3\nUUID={MULTIBOOT_UUID}\nTYPE=ext4\nLABEL=MULTIBOOT\n",
}


def findmnt_for(mount_root: str):
    def resolver(argv: tuple[str, ...]) -> str:
        target = argv[-1]
        if target == mount_root:
            return "/dev/sdb3"
        if target.startswith(mount_root):
            return "/dev/sdb1"
        return ""

    return resolver


def build_workflow(
    tmp_path: Path,
    *,
    payloads: list[dict] | None = None,
    failures: dict[str, CommandResult] | None = None,
    mount_root: str | None = None,
    mounts: tuple[tuple[str, str, str], ...] = (("/dev/nvme0n1p2", "/", "ext4"),),
    stage: bool = True,
) -> tuple[UsbWorkflow, FakeRunner, list[tuple[str, str]]]:
    root = mount_root or str(tmp_path / "media-root")
    runner = FakeRunner(
        lsblk_payloads=payloads or [lsblk_document([fresh_disk()]), lsblk_document([formatted_disk()])],
        blkid=BLKID,
        failures=failures or {},
        findmnt=findmnt_for(root),
    )
    probe = system_probe(tmp_path, mounts=mounts)
    staged: list[tuple[str, str]] = []

    def stage_callback(target: Path, uuid: str) -> list[Path]:
        staged.append((str(target), uuid))
        return staged_tree(target) if stage else []

    workflow = UsbWorkflow(
        "/dev/sdb",
        mount_root=root,
        runner=runner,
        probe=probe,
        root_check=lambda: True,
        stage_callback=stage_callback,
    )
    return workflow, runner, staged


def test_plan_lists_destructive_steps_without_touching_the_device(tmp_path: Path) -> None:
    workflow, runner, _ = build_workflow(tmp_path)
    plan = workflow.plan()
    destructive = [step for step in plan.steps if step.destructive]
    assert [step.argv[0] for step in destructive] == ["fdisk", "mkfs.vfat", "mkfs.ext4", "mkfs.ext4"]
    assert "fdisk" not in runner.commands()
    assert plan.token == "ultrafit-16g-abcdef"
    assert plan.mount_root == str(tmp_path / "media-root")
    assert plan.safety.eligible is True


def test_plan_refuses_unsafe_device(tmp_path: Path) -> None:
    root_disk = disk(name="sdb", size=16 * GIB, removable=False, transport="nvme", serial="NVME", partitions=[partition("sdb", 1, 15 * GIB, mounted=["/"])])
    workflow, runner, _ = build_workflow(
        tmp_path,
        payloads=[lsblk_document([root_disk])],
        mounts=(("/dev/sdb1", "/", "ext4"),),
    )
    with pytest.raises(UnsafeDeviceError) as excinfo:
        workflow.plan()
    assert any("mounted system filesystem" in problem for problem in excinfo.value.report.problems)
    assert runner.commands() == ["lsblk"]


def test_authorization_requires_matching_token(tmp_path: Path) -> None:
    workflow, _, _ = build_workflow(tmp_path)
    with pytest.raises(AuthorizationError, match="requires a confirmation token"):
        workflow.authorize(None)
    with pytest.raises(AuthorizationError, match="token mismatch"):
        workflow.authorize("wrong-token")
    authorization = workflow.authorize("UltraFit-16G-ABCDEF")
    assert authorization.token == "UltraFit-16G-ABCDEF"


def test_authorization_refuses_unsafe_device(tmp_path: Path) -> None:
    root_disk = disk(name="sdb", size=16 * GIB, removable=False, serial="NVME", partitions=[partition("sdb", 1, 15 * GIB, mounted=["/"])])
    workflow, _, _ = build_workflow(tmp_path, payloads=[lsblk_document([root_disk])], mounts=(("/dev/sdb1", "/", "ext4"),))
    with pytest.raises(UnsafeDeviceError):
        workflow.authorize("ultrafit-16g-nvme")


def test_execute_runs_the_expected_sequence(tmp_path: Path) -> None:
    workflow, runner, staged = build_workflow(tmp_path)
    results = workflow.execute(workflow.authorize("ultrafit-16g-abcdef"))
    commands = runner.commands()
    assert commands[0] == "lsblk"
    assert commands.count("fdisk") == 1
    assert "udevadm" in commands
    assert commands.count("mkfs.ext4") == 2
    assert commands.count("blkid") == 3
    assert commands.count("mount") == 2
    assert commands.count("grub-install") == 2
    assert commands[-2:] == ["umount", "umount"]
    fdisk_stdin = runner.called_with("fdisk")[0]
    del fdisk_stdin
    assert "+300M" in (runner.stdin[runner.commands().index("fdisk")] or "")
    assert staged and staged[0][1] == MULTIBOOT_UUID
    assert any(result.description == "verify bootloader and menu" for result in results)


def test_grub_uses_both_firmware_targets(tmp_path: Path) -> None:
    workflow, runner, _ = build_workflow(tmp_path)
    workflow.execute(workflow.authorize("ultrafit-16g-abcdef"))
    invocations = runner.called_with("grub-install")
    assert any("--target=i386-pc" in argv for argv in invocations)
    assert any("--target=x86_64-efi" in argv for argv in invocations)
    assert any("--removable" in argv and "--no-nvram" in argv for argv in invocations)


def test_occupied_mount_root_is_rejected(tmp_path: Path) -> None:
    workflow, runner, _ = build_workflow(tmp_path, mount_root="/mnt", mounts=(("/dev/nvme0n1p2", "/", "ext4"), ("/dev/sdc1", "/mnt", "ext4")))
    with pytest.raises(AuthorizationError, match="already a mount point"):
        workflow.execute(workflow.authorize("ultrafit-16g-abcdef"))
    assert "fdisk" not in runner.commands()


def test_non_empty_mount_root_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "media-root"
    root.mkdir()
    (root / "leftover.txt").write_text("x", encoding="utf-8")
    workflow, runner, _ = build_workflow(tmp_path)
    with pytest.raises(AuthorizationError, match="not empty"):
        workflow.execute(workflow.authorize("ultrafit-16g-abcdef"))
    assert "fdisk" not in runner.commands()


def test_identity_change_stops_before_formatting(tmp_path: Path) -> None:
    workflow, runner, _ = build_workflow(
        tmp_path,
        payloads=[lsblk_document([fresh_disk()]), lsblk_document([formatted_disk(serial="DIFFERENT")])],
    )
    with pytest.raises(IdentityChangedError, match="identity changed"):
        workflow.execute(workflow.authorize("ultrafit-16g-abcdef"))
    assert "mkfs.ext4" not in runner.commands()
    assert "mkfs.vfat" not in runner.commands()


def test_device_disappearing_stops_execution(tmp_path: Path) -> None:
    workflow, runner, _ = build_workflow(tmp_path)
    authorization = workflow.authorize("ultrafit-16g-abcdef")
    runner._payloads = [lsblk_document([])]
    runner._lsblk_index = 0
    with pytest.raises((IdentityChangedError, WorkflowFailure)):
        workflow.execute(authorization)
    assert "fdisk" not in runner.commands()


def test_failure_stops_subsequent_destructive_steps(tmp_path: Path) -> None:
    failures = {"mkfs.ext4": CommandResult(("mkfs.ext4",), 1, "", "device busy")}
    workflow, runner, _ = build_workflow(tmp_path, failures=failures)
    with pytest.raises(WorkflowFailure) as excinfo:
        workflow.execute(workflow.authorize("ultrafit-16g-abcdef"))
    failure = excinfo.value
    assert "mkfs.ext4" in " ".join(failure.failed_argv)
    assert failure.exit_code == 1
    assert failure.last_success == "resolve identity of /dev/sdb1"
    assert runner.called_with("grub-install") == []
    assert "no automatic repartitioning" in failure.report


def test_failure_after_mount_unmounts_only_owned_mounts(tmp_path: Path) -> None:
    failures = {"grub-install": CommandResult(("grub-install",), 2, "", "grub failed")}
    workflow, runner, _ = build_workflow(tmp_path, failures=failures)
    with pytest.raises(WorkflowFailure):
        workflow.execute(workflow.authorize("ultrafit-16g-abcdef"))
    unmounted = [argv[-1] for argv in runner.called_with("umount")]
    root = str(tmp_path / "media-root")
    assert unmounted == [f"{root}/boot/efi", root]


def test_cleanup_does_not_touch_unrelated_mounts(tmp_path: Path) -> None:
    workflow, runner, _ = build_workflow(tmp_path)
    workflow.execute(workflow.authorize("ultrafit-16g-abcdef"))
    unmounted = [argv[-1] for argv in runner.called_with("umount")]
    assert "/media/stick" not in unmounted
    assert all(path.startswith(str(tmp_path)) for path in unmounted)


def test_staging_uuid_comes_from_blkid(tmp_path: Path) -> None:
    workflow, _, staged = build_workflow(tmp_path)
    workflow.execute(workflow.authorize("ultrafit-16g-abcdef"))
    assert staged[0][1] == MULTIBOOT_UUID
    assert staged[0][1] != EFI_UUID


def test_execute_requires_root(tmp_path: Path) -> None:
    workflow, runner, _ = build_workflow(tmp_path)
    workflow._root_check = lambda: False
    with pytest.raises(AuthorizationError, match="requires root"):
        workflow.execute(workflow.authorize("ultrafit-16g-abcdef"))
    assert "fdisk" not in runner.commands()


def test_missing_staging_callback_fails_safely(tmp_path: Path) -> None:
    root = str(tmp_path / "media-root")
    runner = FakeRunner(
        lsblk_payloads=[lsblk_document([fresh_disk()]), lsblk_document([formatted_disk()])],
        blkid=BLKID,
        findmnt=findmnt_for(root),
    )
    probe = system_probe(tmp_path)
    workflow = UsbWorkflow("/dev/sdb", mount_root=root, runner=runner, probe=probe, root_check=lambda: True)
    with pytest.raises(WorkflowFailure, match="no staging callback"):
        workflow.execute(workflow.authorize("ultrafit-16g-abcdef"))
