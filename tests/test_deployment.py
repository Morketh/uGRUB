"""Deployment backends: plans, artifacts and safety."""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers import ingest, preseed_documents
from provisioning.deployment.base import Artifact, DeploymentPlan
from provisioning.deployment.pxe import HttpPaths, NetworkOptions, PxeBackend
from provisioning.deployment.usb import PARTITIONS, UsbBackend
from provisioning.errors import ValidationError
from provisioning.grub.generate import GrubOptions
from provisioning.grub.model import build_menu_model
from provisioning.media.detect import ClassificationRules
from provisioning.media.manifest import MediaManifest
from provisioning.profiles.load import ProfileRegistry
from provisioning.workspace import Workspace


def model_for(record, registry: ProfileRegistry, rules: ClassificationRules, target: str):  # noqa: ANN001, ANN201
    manifest = MediaManifest()
    manifest.add(record)
    return build_menu_model(list(manifest.records.values()), registry, rules, target)


def test_usb_partition_layout_matches_legacy_script() -> None:
    assert [(part.number, part.size, part.label, part.filesystem) for part in PARTITIONS] == [
        (1, "+300M", "EFI", "vfat"),
        (2, "+500M", "SHARED", "ext4"),
        (3, "", "MULTIBOOT", "ext4"),
    ]


def test_usb_plan_generates_both_firmware_configs(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    plan = UsbBackend().plan(model_for(record, registry, rules, "usb"), GrubOptions(), preseed_documents=preseed_documents(registry))
    assert plan.validate() == []
    destinations = {artifact.relative_path for artifact in plan.artifacts}
    assert {"generated/usb/bios/grub.cfg", "generated/usb/uefi/grub.cfg", "boot/grub/grub.cfg"} <= destinations
    assert any(path.startswith("boot/grub/preseed/") for path in destinations)
    assert not any("pxe" in path for path in destinations)


def test_usb_plan_omits_host_actions_without_device(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    plan = UsbBackend().plan(model_for(record, registry, rules, "usb"), GrubOptions())
    assert plan.host_actions == []
    assert any("never automated" in warning for warning in plan.warnings)


def test_usb_plan_prints_grub_install_for_both_firmwares(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    plan = UsbBackend().plan(model_for(record, registry, rules, "usb"), GrubOptions(), device="/dev/sdz")
    commands = "\n".join(plan.host_actions)
    assert "grub-install --target=i386-pc" in commands
    assert "grub-install --target=x86_64-efi" in commands
    assert "mkfs.vfat -F 32 -n EFI /dev/sdz1" in commands
    assert "mkfs.ext4 -F -L MULTIBOOT /dev/sdz3" in commands


def test_usb_backend_rejects_pxe_model(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    with pytest.raises(ValidationError, match="usb backend received"):
        UsbBackend().plan(model_for(record, registry, rules, "pxe"), GrubOptions())


def test_usb_apply_writes_files_beneath_root(
    tmp_path: Path, workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry
) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    plan = UsbBackend().plan(model_for(record, registry, rules, "usb"), GrubOptions())
    root = tmp_path / "stick"
    written = UsbBackend().apply(plan, root)
    assert written
    assert (root / "boot" / "grub" / "grub.cfg").is_file()
    assert "search --no-floppy" in (root / "boot" / "grub" / "grub.cfg").read_text(encoding="utf-8")


def test_usb_apply_dry_run_writes_nothing(
    tmp_path: Path, workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry
) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    plan = UsbBackend().plan(model_for(record, registry, rules, "usb"), GrubOptions())
    root = tmp_path / "stick"
    written = UsbBackend().apply(plan, root, dry_run=True)
    assert written
    assert not root.exists()


def test_apply_refuses_destinations_outside_root(tmp_path: Path) -> None:
    plan = DeploymentPlan(target="usb")
    plan.artifacts.append(Artifact(relative_path="../escape.txt", content="x"))
    with pytest.raises(ValidationError):
        UsbBackend().apply(plan, tmp_path / "root")


def test_plan_rejects_duplicate_destinations() -> None:
    plan = DeploymentPlan(target="pxe")
    plan.artifacts.append(Artifact(relative_path="a.txt", content="1"))
    plan.artifacts.append(Artifact(relative_path="a.txt", content="2"))
    assert any("duplicate destination" in problem for problem in plan.validate())


def test_artifact_requires_exactly_one_source() -> None:
    assert Artifact(relative_path="a").validate()
    assert Artifact(relative_path="a", content="x", source=Path("/etc/hostname")).validate()
    assert Artifact(relative_path="a", content="x").validate() == []


def test_pxe_plan_generates_proxy_dhcp_config(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    plan = PxeBackend().plan(
        model_for(record, registry, rules, "pxe"),
        GrubOptions(),
        network=NetworkOptions(interface="vmbr1"),
        preseed_documents=preseed_documents(registry),
    )
    assert plan.validate() == []
    dnsmasq = next(artifact for artifact in plan.artifacts if artifact.relative_path.endswith("dnsmasq.conf"))
    text = dnsmasq.content or ""
    assert "interface=vmbr1" in text
    assert "dhcp-range=192.168.2.0,proxy,255.255.255.0" in text
    assert "dhcp-boot=tag:efi-x86_64,grubnetx64.efi" in text
    assert "port=0" in text
    assert "enable-tftp" not in text
    assert 'pxe-service=7,"Boot UEFI PXE (GRUB)",grubnetx64.efi' in text
    assert "dhcp-boot=tag:efi-x86_64,grubnetx64.efi" in text


def test_proxy_dhcp_uses_the_configured_bootfile(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    plan = PxeBackend().plan(
        model_for(record, registry, rules, "pxe"),
        GrubOptions(),
        network=NetworkOptions(bootfile="shimx64.efi"),
        preseed_documents=preseed_documents(registry),
    )
    dnsmasq = next(artifact for artifact in plan.artifacts if artifact.relative_path == "generated/pxe/dnsmasq.conf")
    text = dnsmasq.content or ""
    assert 'pxe-service=7,"Boot UEFI PXE (GRUB)",shimx64.efi,192.168.2.104' in text
    assert "dhcp-boot=tag:efi-x86_64,shimx64.efi" in text


def test_pxe_plan_never_activates_services(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    plan = PxeBackend().plan(model_for(record, registry, rules, "pxe"), GrubOptions())
    joined = "\n".join(plan.host_actions)
    assert "systemctl reload dnsmasq" in joined
    assert "systemctl restart" not in joined
    assert any("out of scope" in warning for warning in plan.warnings)


def test_pxe_plan_writes_preseed_and_tftp_manifest(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    plan = PxeBackend().plan(model_for(record, registry, rules, "pxe"), GrubOptions(), preseed_documents=preseed_documents(registry))
    destinations = {artifact.relative_path for artifact in plan.artifacts}
    assert "preseed/trinitycore-bnet.cfg" in destinations
    assert "generated/pxe/grub/grub.cfg" in destinations
    assert "generated/pxe/tftp-manifest.txt" in destinations


def test_pxe_plan_generates_http_config_for_the_store(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    plan = PxeBackend().plan(
        model_for(record, registry, rules, "pxe"),
        GrubOptions(),
        http_paths=HttpPaths(root="/srv/store", media_prefix="/media", preseed_prefix="/preseed", iso_root="/srv/iso", iso_prefix="/iso"),
        preseed_documents=preseed_documents(registry),
    )
    nginx = next(artifact for artifact in plan.artifacts if artifact.relative_path == "generated/pxe/nginx.conf")
    text = nginx.content or ""
    assert "listen 80 so_keepalive=60:10:3;" in text
    assert "send_timeout 5s;" in text
    assert "keepalive_timeout 5s;" in text
    assert "reset_timedout_connection on;" in text
    assert "location /media/ {" in text
    assert "alias /srv/store/media/;" in text
    assert "location /preseed/ {" in text
    assert "alias /srv/store/preseed/;" in text
    assert "location /onboarding/ {" in text
    assert "alias /srv/store/onboarding/;" in text
    assert "location /iso/ {" in text
    assert "alias /srv/iso/;" in text
    assert "location /grub/uefi/ {" in text
    assert "alias /srv/store/generated/pxe/uefi/;" in text
    assert "location /grub/bios/ {" in text
    assert "alias /srv/store/generated/pxe/bios/;" in text
    assert "location /grub/themes/ {" in text
    assert "alias /srv/themes/;" in text
    assert "location = /healthz {" in text
    assert "return 404;" in text


def test_pxe_plan_ships_the_host_onboarding_package(
    workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry
) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    plan = PxeBackend().plan(model_for(record, registry, rules, "pxe"), GrubOptions(), preseed_documents=preseed_documents(registry))
    assert not plan.problems
    onboarding = {a.relative_path: a for a in plan.artifacts if a.relative_path.startswith("onboarding/")}
    # the runners, the collectors, the agent drop-in, the cron pair and the sudoers entry
    for name in (
        "onboarding/onboarding.sh",
        "onboarding/proxmox-node-onboarding.sh",
        "onboarding/docker-node-onboarding.sh",
        "onboarding/zbx-hwmon.py",
        "onboarding/zbx-smart.py",
        "onboarding/zbx-smartctl",
        "onboarding/zbx-agent-hwmon.conf",
        "onboarding/zbx-hwmon.cron",
        "onboarding/zbx-smart.cron",
        "onboarding/zabbix-hwmon.sudoers",
    ):
        assert name in onboarding, name
        assert onboarding[name].source is not None
    assert onboarding["onboarding/proxmox-node-onboarding.sh"].mode == 0o755
    assert onboarding["onboarding/docker-node-onboarding.sh"].mode == 0o755
    assert onboarding["onboarding/zbx-agent-hwmon.conf"].mode == 0o644


def test_http_config_omits_the_iso_location_without_a_source_repository(
    workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry
) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    plan = PxeBackend().plan(
        model_for(record, registry, rules, "pxe"),
        GrubOptions(),
        http_paths=HttpPaths(root="/srv/store"),
        preseed_documents=preseed_documents(registry),
    )
    nginx = next(artifact for artifact in plan.artifacts if artifact.relative_path == "generated/pxe/nginx.conf")
    text = nginx.content or ""
    assert "/media/" in text
    assert "location /iso/ {" not in text


def test_http_paths_normalise_trailing_slashes() -> None:
    paths = HttpPaths(root="/srv/store/", media_prefix="/media/", preseed_prefix="/preseed/", iso_root="/srv/iso/", iso_prefix="/iso/", themes_root="/srv/themes/")
    assert (paths.root, paths.media_prefix, paths.preseed_prefix) == ("/srv/store", "/media", "/preseed")
    assert (paths.iso_root, paths.iso_prefix, paths.themes_root) == ("/srv/iso", "/iso", "/srv/themes")


def test_pxe_chainload_config_brings_the_network_up(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    plan = PxeBackend().plan(model_for(record, registry, rules, "pxe"), GrubOptions(), preseed_documents=preseed_documents(registry))
    chainload = next(artifact for artifact in plan.artifacts if artifact.relative_path == "generated/pxe/grub/grub.cfg")
    text = chainload.content or ""
    assert "insmod net" in text
    assert "insmod efinet" in text
    assert "configfile (http," in text
    assert "/grub/uefi/grub.cfg" in text
    # UEFI inherits the firmware lease; only the BIOS branch runs DHCP itself.
    efi_branch = text.split('if [ "$grub_platform" = "efi" ]; then', 1)[1].split("else", 1)[0]
    assert "net_bootp" not in efi_branch


def test_pxe_plan_detects_missing_media_in_http_root(
    workspace: Workspace, tmp_path: Path, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry
) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    plan = PxeBackend().plan(
        model_for(record, registry, rules, "pxe"),
        GrubOptions(),
        http_root=tmp_path / "empty-root",
        preseed_documents=preseed_documents(registry),
    )
    assert any("staged media missing" in problem for problem in plan.problems)


def test_pxe_backend_rejects_usb_model(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    with pytest.raises(ValidationError, match="pxe backend received"):
        PxeBackend().plan(model_for(record, registry, rules, "usb"), GrubOptions())


def test_pxe_plan_ships_every_menu_level(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """Level files reached by Back/Main Menu must exist in the deployment plan."""
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    plan = PxeBackend().plan(
        model_for(record, registry, rules, "pxe"),
        GrubOptions(),
        preseed_documents=preseed_documents(registry),
    )
    destinations = [artifact.relative_path for artifact in plan.artifacts]
    for firmware in ("bios", "uefi"):
        assert f"generated/pxe/{firmware}/grub.cfg" in destinations
        assert f"generated/pxe/{firmware}/menu/production.cfg" in destinations
        assert any(path.startswith(f"generated/pxe/{firmware}/menu/production-debian-") for path in destinations)
    assert plan.validate() == []


def test_usb_plan_installs_menu_levels_on_the_stick(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """The removable-media tree needs the level files next to boot/grub/grub.cfg."""
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    plan = UsbBackend().plan(
        model_for(record, registry, rules, "usb"),
        GrubOptions(uuid="ABCD-1234"),
        preseed_documents=preseed_documents(registry),
    )
    destinations = [artifact.relative_path for artifact in plan.artifacts]
    assert "boot/grub/grub.cfg" in destinations
    assert "boot/grub/menu/production.cfg" in destinations
    assert any(path.startswith("boot/grub/menu/production-debian-") for path in destinations)


def test_dnsmasq_advertises_a_legacy_bootfile(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """Legacy BIOS clients must be handed a payload that exists at the TFTP root."""
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    plan = PxeBackend().plan(
        model_for(record, registry, rules, "pxe"),
        GrubOptions(),
        network=NetworkOptions(bootfile="shimx64.efi", bios_bootfile="grub/i386-pc/core.0"),
        preseed_documents=preseed_documents(registry),
    )
    text = next(artifact.content or "" for artifact in plan.artifacts if artifact.relative_path == "generated/pxe/dnsmasq.conf")
    assert "pxe-service=7,\"Boot UEFI PXE (GRUB)\",shimx64.efi,192.168.2.104" in text
    assert "pxe-service=0,\"Boot BIOS PXE (GRUB)\",grub/i386-pc/core.0,192.168.2.104" in text
    assert "dhcp-boot=tag:!efi-x86_64,grub/i386-pc/core.0,192.168.2.104" in text
    assert "pxelinux.0" not in text


def test_tftp_chainload_selects_a_menu_per_firmware(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """One TFTP config must route UEFI and legacy BIOS to their own menus."""
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    plan = PxeBackend().plan(model_for(record, registry, rules, "pxe"), GrubOptions(), preseed_documents=preseed_documents(registry))
    text = next(artifact.content or "" for artifact in plan.artifacts if artifact.relative_path == "generated/pxe/grub/grub.cfg")
    assert 'if [ "$grub_platform" = "efi" ]; then' in text
    assert "insmod efinet" in text
    assert "/grub/uefi/grub.cfg" in text
    assert "insmod pxe" in text
    assert "/grub/bios/grub.cfg" in text
    efi_branch, bios_branch = text.split('if [ "$grub_platform" = "efi" ]; then', 1)[1].split("else", 1)
    assert "net_bootp" not in efi_branch
    assert "net_bootp" in bios_branch


def test_bios_nbp_config_is_embedded_and_self_sufficient(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """The BIOS image must bring the network up before it reads anything over it."""
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    plan = PxeBackend().plan(model_for(record, registry, rules, "pxe"), GrubOptions(), preseed_documents=preseed_documents(registry))
    text = next(artifact.content or "" for artifact in plan.artifacts if artifact.relative_path == "generated/pxe/grub/grub-bios.cfg")
    body = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
    assert "insmod pxe" in body
    assert body.index("net_bootp") < body.index("configfile")
    assert "/grub/bios/grub.cfg" in text
    assert "efinet" not in text
    assert "grub-mkimage -O i386-pc-pxe" in text
