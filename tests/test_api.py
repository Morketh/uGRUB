"""Automation API: services, models, validation and shared state."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from provisioning.api.application import ProvisioningApplication, load_pxe_settings
from provisioning.api.media import MediaService, deployment_path, media_identifier, payload_map
from provisioning.api.menus import MenuService, grub_options
from provisioning.api.models import DeploymentPlanView, OperationRecord
from provisioning.api.profiles import ProfileService
from provisioning.api.pxe import PxeService
from provisioning.api.usb import UsbService
from provisioning.errors import DuplicateMediaError, ProvisioningError, ValidationError
from usb_fixtures import FakeRunner, disk, lsblk_document, partition, system_probe


def application(repo_root: Path, tmp_path: Path) -> ProvisioningApplication:
    return ProvisioningApplication(repo_root, tmp_path / "state")


def test_health_reports_clean_configuration(repo_root: Path, tmp_path: Path) -> None:
    assert application(repo_root, tmp_path).health() == []


def test_settings_come_from_configuration(repo_root: Path, tmp_path: Path) -> None:
    settings = load_pxe_settings(repo_root)
    assert settings.http_base == "192.168.2.104"
    assert settings.mount_root == "/mnt/ugrub"
    assert settings.theme == "Stylish"


def test_missing_settings_file_falls_back_to_defaults(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    settings = load_pxe_settings(repository)
    assert settings.http_base
    assert settings.tftp_server


def test_media_add_and_views(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    app = application(repo_root, tmp_path)
    service = MediaService(app)
    result = service.add(debian_iso, ("usb", "pxe"))
    assert result.dry_run is False
    assert result.media_id == "debian-13.3.0-amd64"
    views = service.views()
    assert len(views) == 1
    view = views[0]
    assert view.target("usb").staged is True
    assert view.target("pxe").staged is True
    assert view.firmware == "BIOS + UEFI"
    assert view.sha256


def test_media_add_dry_run_leaves_manifest_empty(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    app = application(repo_root, tmp_path)
    result = MediaService(app).add(debian_iso, ("usb",), dry_run=True)
    assert result.dry_run is True
    assert not app.workspace.manifest_path.exists()


def test_media_add_rejects_unsupported_layout(repo_root: Path, tmp_path: Path, windows_iso: Path) -> None:
    app = application(repo_root, tmp_path)
    with pytest.raises(ValidationError, match="no implemented boot adapter"):
        MediaService(app).add(windows_iso, ("usb",))


@pytest.mark.slow
def test_media_add_stages_proxmox_for_network_boot(repo_root: Path, tmp_path: Path, proxmox_iso: Path) -> None:
    app = application(repo_root, tmp_path)
    result = MediaService(app).add(proxmox_iso, ("pxe",), name="Proxmox VE 9.1-1")
    assert result.media_id == "proxmox-9.1-amd64"
    record = app.manifest.records[result.media_id]
    assert record.capabilities.pxe is True
    assert record.capabilities.unattended is False
    menu = MenuService(app).preview("pxe", "uefi", grub_options(app))
    assert "payload/initrd.img" in menu
    assert "preseed/url=" not in menu


def test_media_remove_only_targets_requested(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    app = application(repo_root, tmp_path)
    service = MediaService(app)
    added = service.add(debian_iso, ("usb", "pxe"))
    service.remove(added.media_id, ("usb",))
    view = service.views()[0]
    assert view.target("usb").staged is False
    assert view.target("pxe").staged is True


def test_media_identifier_and_paths_are_shared() -> None:
    assert deployment_path("usb", "production", "debian", "id") == "images/production/debian/id"
    assert deployment_path("pxe", "production", "debian", "id") == "media/pxe/production/debian/id"


def test_profiles_resolve_and_preview(repo_root: Path, tmp_path: Path) -> None:
    service = ProfileService(application(repo_root, tmp_path))
    views = service.views()
    assert [view.profile_id for view in views] == ["server", "trinitycore-bnet"]
    assert all(view.valid for view in views)
    preview = service.preview("trinitycore-bnet")
    assert "pkgsel/include" in preview.preseed
    assert "build-essential" in preview.preseed
    assert "ssh-server" in preview.preseed
    assert preview.valid


def test_menu_preview_contains_both_targets(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    app = application(repo_root, tmp_path)
    MediaService(app).add(debian_iso, ("usb", "pxe"))
    service = MenuService(app)
    options = grub_options(app)
    usb_text = service.preview("usb", "uefi", options)
    pxe_text = service.preview("pxe", "uefi", options)
    assert "search --no-floppy" in usb_text
    assert "(http," in pxe_text
    assert "--fs-uuid" not in pxe_text


def test_write_menus_produces_independent_artifacts(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    app = application(repo_root, tmp_path)
    MediaService(app).add(debian_iso, ("usb", "pxe"))
    written = MenuService(app).write(("usb", "pxe"), grub_options(app))
    names = {path.name for path in written}
    assert "grub.cfg" in names
    assert (app.workspace.root / "generated" / "usb" / "uefi" / "grub.cfg").is_file()
    assert (app.workspace.root / "generated" / "pxe" / "uefi" / "grub.cfg").is_file()


def test_pxe_config_and_bootloader_inventory(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    app = application(repo_root, tmp_path)
    MediaService(app).add(debian_iso, ("pxe",))
    MenuService(app).write(("pxe",), grub_options(app))
    service = PxeService(app)
    config = service.config()
    assert config.media_count == 1
    assert config.http_base == "192.168.2.104"
    assert config.dnsmasq_present is True
    entries = {entry.name: entry for entry in service.bootloaders()}
    assert "grubnetx64.efi" in entries
    assert entries["grubnetx64.efi"].exists is False
    assert any("missing UEFI loader" in problem for problem in service.missing_bootloaders())


def test_pxe_bootloader_inventory_detects_present_files(repo_root: Path, tmp_path: Path) -> None:
    app = application(repo_root, tmp_path)
    tftp = app.workspace.root / "tftp"
    tftp.mkdir(parents=True)
    for name in ("grubnetx64.efi", "pxelinux.0", "ldlinux.c32"):
        (tftp / name).write_bytes(b"loader")
    entries = {entry.name: entry for entry in PxeService(app).bootloaders()}
    assert entries["grubnetx64.efi"].status == "present"
    assert entries["grubnetx64.efi"].sha256
    assert not any("missing" in problem for problem in PxeService(app).missing_bootloaders())


def test_pxe_diagnostics_are_read_only_and_honest(repo_root: Path, tmp_path: Path) -> None:
    app = application(repo_root, tmp_path)
    checks = {check.check_id: check for check in PxeService(app).diagnostics()}
    assert checks["http-reachable"].status == "skip"
    assert checks["dhcp-options"].status == "skip"
    assert "no local check" in checks["nfs-store"].detail
    assert checks["loader-uefi"].status == "fail"


def test_pxe_services_never_claim_running_state(repo_root: Path, tmp_path: Path) -> None:
    services = PxeService(application(repo_root, tmp_path)).services()
    assert {service.name for service in services} == {"http", "tftp", "dnsmasq"}
    assert all(service.state == "unknown" for service in services)


def test_pxe_clients_are_an_honest_empty_state(repo_root: Path, tmp_path: Path) -> None:
    clients, note = PxeService(application(repo_root, tmp_path)).clients()
    assert clients == []
    assert "no pxe client inventory source" in note.lower()


def test_usb_plan_uses_shared_safety(repo_root: Path, tmp_path: Path) -> None:
    runner = FakeRunner(lsblk_payloads=[lsblk_document([disk(name="sdb", size=16 * 1024**3, partitions=[])])])
    probe = system_probe(tmp_path)
    app = application(repo_root, tmp_path)
    service = UsbService(app, runner=runner, probe=probe, mount_root=str(tmp_path / "mnt"))
    plan = service.plan("/dev/sdb")
    assert isinstance(plan, DeploymentPlanView)
    assert plan.target == "usb"
    assert plan.token == "ultrafit-16g-abcdef"
    assert plan.destructive_steps
    assert not plan.problems


def test_usb_plan_refuses_system_disk(repo_root: Path, tmp_path: Path) -> None:
    root_disk = disk(
        name="nvme0n1",
        size=400 * 1024**3,
        transport="nvme",
        removable=False,
        serial="ROOT",
        partitions=[partition("nvme0n1", 2, 390 * 1024**3, mounted=["/"])],
    )
    runner = FakeRunner(lsblk_payloads=[lsblk_document([root_disk])])
    app = application(repo_root, tmp_path)
    service = UsbService(app, runner=runner, probe=system_probe(tmp_path), mount_root=str(tmp_path / "mnt"))
    from provisioning.deployment.usb_device.workflow import UnsafeDeviceError

    with pytest.raises(UnsafeDeviceError):
        service.plan("/dev/nvme0n1")


def test_usb_discovery_reports_error_without_raising(repo_root: Path, tmp_path: Path) -> None:
    from provisioning.deployment.usb_device.runner import CommandResult

    runner = FakeRunner(lsblk_payloads=[lsblk_document([])], failures={"lsblk": CommandResult(("lsblk",), 127, "", "lsblk: not found")})
    app = application(repo_root, tmp_path)
    service = UsbService(app, runner=runner, probe=system_probe(tmp_path), mount_root=str(tmp_path / "mnt"))
    views, error = service.discover()
    assert views == []
    assert error


def test_history_records_and_refuses_secrets(repo_root: Path, tmp_path: Path) -> None:
    app = application(repo_root, tmp_path)
    record = app.history.start("pxe.plan", target="pxe", summary="generate artifacts")
    app.history.finish(record, status="ok", steps=("write menus",))
    stored = app.history.list()
    assert stored[0].status == "ok"
    assert stored[0].steps == ("write menus",)
    with pytest.raises(ProvisioningError, match="refuses to store"):
        app.history.append(OperationRecord(operation_id="x", kind="test", status="ok", started="now", summary="password=hunter2"))


def test_history_survives_corrupt_lines(repo_root: Path, tmp_path: Path) -> None:
    app = application(repo_root, tmp_path)
    path = app.workspace.root / "history" / "operations.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("not json\n", encoding="utf-8")
    assert app.history.list() == []


def test_api_and_cli_listing_agree(repo_root: Path, tmp_path: Path, debian_iso: Path, capsys) -> None:  # noqa: ANN001
    app = application(repo_root, tmp_path)
    MediaService(app).add(debian_iso, ("usb",))
    api_ids = [view.media_id for view in MediaService(app).views()]
    from provisioning.cli import main

    code = main(["--repo", str(repo_root), "--root", str(tmp_path / "state"), "provision", "list-media", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert [row["media_id"] for row in payload] == api_ids


def test_dashboard_uses_backend_state(repo_root: Path, tmp_path: Path, debian_iso: Path) -> None:
    app = application(repo_root, tmp_path)
    MediaService(app).add(debian_iso, ("usb", "pxe"))
    data = app.dashboard()
    assert data.media_total == 1
    assert data.media_by_category == {"production": 1}
    assert data.profiles_total == 2
    assert data.profiles_invalid == 0
    assert data.pxe is not None
    assert data.media_pxe_staged == 1


def test_payload_map_requires_kernel_for_debian(debian_iso: Path, repo_root: Path) -> None:
    from provisioning.media.detect import classify
    from provisioning.media.inspect import inspect_iso

    image = inspect_iso(debian_iso)
    metadata = classify(image, __import__("provisioning.media.detect", fromlist=["ClassificationRules"]).ClassificationRules.load(repo_root / "config"))
    payloads = payload_map(image, metadata.handler, metadata.family, False)
    assert payloads["kernel"] == "install.amd/vmlinuz"


def test_media_identifier_is_stable(monkeypatch, repo_root: Path) -> None:  # noqa: ANN001
    from types import SimpleNamespace

    metadata = SimpleNamespace(distro="Debian", version="13.3.0", arch="amd64")
    assert media_identifier(metadata) == "debian-13.3.0-amd64"


def test_media_identifier_disambiguates_editions(repo_root: Path, ubuntu_desktop_iso: Path, ubuntu_server_iso: Path) -> None:
    from provisioning.media.detect import ClassificationRules, classify
    from provisioning.media.inspect import inspect_iso

    rules = ClassificationRules.load(repo_root / "config")
    desktop = media_identifier(classify(inspect_iso(ubuntu_desktop_iso), rules))
    server = media_identifier(classify(inspect_iso(ubuntu_server_iso), rules))
    assert desktop == "ubuntu-24.04.4-desktop-amd64"
    assert server == "ubuntu-24.04.4-server-amd64"


def test_media_identifier_keeps_ids_without_an_edition(
    repo_root: Path,
    debian_iso: Path,
    kali_iso: Path,
    ubuntu_24043_iso: Path,
    ubuntu_2510_iso: Path,
) -> None:
    from provisioning.media.detect import ClassificationRules, classify
    from provisioning.media.inspect import inspect_iso

    rules = ClassificationRules.load(repo_root / "config")
    identifiers = {path.name: media_identifier(classify(inspect_iso(path), rules)) for path in (debian_iso, kali_iso, ubuntu_24043_iso, ubuntu_2510_iso)}
    assert identifiers[debian_iso.name] == "debian-13.3.0-amd64"
    assert identifiers[kali_iso.name] == "kali-2025.2-amd64"
    assert identifiers[ubuntu_24043_iso.name] == "ubuntu-24.04.3-amd64"
    assert identifiers[ubuntu_2510_iso.name] == "ubuntu-25.10-amd64"


def test_media_identifier_is_repeatable(repo_root: Path, ubuntu_desktop_iso: Path) -> None:
    from provisioning.media.detect import ClassificationRules, classify
    from provisioning.media.inspect import inspect_iso

    rules = ClassificationRules.load(repo_root / "config")
    first = media_identifier(classify(inspect_iso(ubuntu_desktop_iso), rules))
    second = media_identifier(classify(inspect_iso(ubuntu_desktop_iso), rules))
    assert first == second == "ubuntu-24.04.4-desktop-amd64"


def test_both_ubuntu_editions_coexist_and_stage_separately(
    repo_root: Path,
    tmp_path: Path,
    ubuntu_desktop_iso: Path,
    ubuntu_server_iso: Path,
) -> None:
    app = application(repo_root, tmp_path)
    service = MediaService(app)
    desktop = service.add(ubuntu_desktop_iso, ("usb",))
    server = service.add(ubuntu_server_iso, ("usb",))

    assert desktop.media_id == "ubuntu-24.04.4-desktop-amd64"
    assert server.media_id == "ubuntu-24.04.4-server-amd64"
    views = {view.media_id: view for view in service.views()}
    assert sorted(views) == ["ubuntu-24.04.4-desktop-amd64", "ubuntu-24.04.4-server-amd64"]

    desktop_dir = app.workspace.media_dir("usb", "production", "debian") / desktop.media_id
    server_dir = app.workspace.media_dir("usb", "production", "debian") / server.media_id
    assert desktop_dir != server_dir
    assert (desktop_dir / ubuntu_desktop_iso.name).is_file()
    assert (server_dir / ubuntu_server_iso.name).is_file()
    assert views[desktop.media_id].usb_path == f"images/production/debian/{desktop.media_id}"
    assert views[server.media_id].usb_path == f"images/production/debian/{server.media_id}"
    assert views[desktop.media_id].name == "Ubuntu 24.04.4 Desktop"
    assert views[server.media_id].name == "Ubuntu 24.04.4 Server"

    with pytest.raises(DuplicateMediaError):
        service.add(ubuntu_desktop_iso, ("usb",))


def test_editions_render_as_distinct_menu_entries(repo_root: Path, tmp_path: Path, ubuntu_desktop_iso: Path, ubuntu_server_iso: Path) -> None:
    app = application(repo_root, tmp_path)
    service = MediaService(app)
    service.add(ubuntu_desktop_iso, ("usb",))
    service.add(ubuntu_server_iso, ("usb",))
    text = MenuService(app).preview("usb", "uefi", grub_options(app))
    assert "Ubuntu 24.04.4 Desktop" in text
    assert "Ubuntu 24.04.4 Server" in text


def register_legacy_record(app: ProvisioningApplication, iso: Path, media_id: str) -> None:
    """Register a record the way the pre-edition schema would have keyed it."""
    from provisioning.media.manifest import BootCapabilities, MediaRecord

    app.manifest.add(
        MediaRecord(
            media_id=media_id,
            name="Ubuntu 24.04.3",
            category="production",
            family="debian",
            distro="ubuntu",
            version="24.04.3",
            arch="amd64",
            handler="casper_live",
            iso_filename=iso.name,
            iso_size=iso.stat().st_size,
            capabilities=BootCapabilities(bios=True, uefi=True, usb=True, pxe=True, normal=True),
        )
    )
    app.save_manifest()


def test_readd_reuses_the_registered_identifier(repo_root: Path, tmp_path: Path, ubuntu_24043_server_iso: Path) -> None:
    app = application(repo_root, tmp_path)
    register_legacy_record(app, ubuntu_24043_server_iso, "ubuntu-24.04.3-amd64")
    service = MediaService(app)

    with pytest.raises(DuplicateMediaError):
        service.add(ubuntu_24043_server_iso, ("usb",))

    added = service.add(ubuntu_24043_server_iso, ("usb",), overwrite=True)
    assert added.media_id == "ubuntu-24.04.3-amd64"
    assert list(app.manifest.records) == ["ubuntu-24.04.3-amd64"]
    record = app.manifest.records["ubuntu-24.04.3-amd64"]
    assert record.edition == "server"
    assert any("reused registered id ubuntu-24.04.3-amd64" in note for note in record.notes)


def test_readd_dry_run_reports_the_registered_identifier(repo_root: Path, tmp_path: Path, ubuntu_24043_server_iso: Path) -> None:
    app = application(repo_root, tmp_path)
    register_legacy_record(app, ubuntu_24043_server_iso, "ubuntu-24.04.3-amd64")
    before = app.workspace.manifest_path.read_text(encoding="utf-8")
    with pytest.raises(DuplicateMediaError):
        MediaService(app).add(ubuntu_24043_server_iso, ("usb",), dry_run=True)
    result = MediaService(app).add(ubuntu_24043_server_iso, ("usb",), dry_run=True, overwrite=True)
    assert result.media_id == "ubuntu-24.04.3-amd64"
    assert app.workspace.manifest_path.read_text(encoding="utf-8") == before


def test_a_different_image_of_the_same_release_gets_the_edition_identifier(
    repo_root: Path,
    tmp_path: Path,
    ubuntu_24043_server_iso: Path,
    ubuntu_24043_desktop_iso: Path,
) -> None:
    app = application(repo_root, tmp_path)
    register_legacy_record(app, ubuntu_24043_server_iso, "ubuntu-24.04.3-amd64")
    added = MediaService(app).add(ubuntu_24043_desktop_iso, ("usb",))
    assert added.media_id == "ubuntu-24.04.3-desktop-amd64"
    assert sorted(app.manifest.records) == ["ubuntu-24.04.3-amd64", "ubuntu-24.04.3-desktop-amd64"]
