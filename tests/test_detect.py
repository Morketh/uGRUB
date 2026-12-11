"""Classification and capability detection."""

from __future__ import annotations

from pathlib import Path

import pytest

from provisioning.errors import ClassificationError
from provisioning.media.detect import ClassificationRules, classify
from provisioning.media.inspect import inspect_iso


def test_debian_classification(debian_iso: Path, rules: ClassificationRules) -> None:
    result = classify(inspect_iso(debian_iso), rules)
    assert (result.family, result.distro, result.category) == ("debian", "debian", "production")
    assert result.version == "13.3.0"
    assert result.arch == "amd64"
    assert result.handler == "debian_installer"
    assert result.bios and result.uefi
    assert result.usb and result.pxe


def test_kali_is_security(debian_iso: Path, kali_iso: Path, rules: ClassificationRules) -> None:
    result = classify(inspect_iso(kali_iso), rules)
    assert result.distro == "kali"
    assert result.category == "security"
    assert result.version == "2025.2"
    assert result.handler == "debian_live"


def test_ubuntu_uses_casper(kali_iso: Path, ubuntu_iso: Path, rules: ClassificationRules) -> None:
    result = classify(inspect_iso(ubuntu_iso), rules)
    assert result.family == "debian"
    assert result.distro == "ubuntu"
    assert result.handler == "casper_live"


def test_rhel_detection(rhel_iso: Path, rules: ClassificationRules) -> None:
    result = classify(inspect_iso(rhel_iso), rules)
    assert result.family == "rhel"
    assert result.handler == "rhel_installer"
    assert result.version == "9.5"


def test_windows_is_not_network_bootable(windows_iso: Path, rules: ClassificationRules) -> None:
    result = classify(inspect_iso(windows_iso), rules)
    assert result.family == "windows"
    assert result.handler == "windows_setup"
    assert result.pxe is False


def test_proxmox_detection(proxmox_iso: Path, rules: ClassificationRules) -> None:
    result = classify(inspect_iso(proxmox_iso), rules, unattended_profiles=("server",))
    assert (result.family, result.distro) == ("proxmox", "proxmox")
    assert result.version == "9.1"
    assert result.arch == "amd64"
    assert result.handler == "proxmox_installer"
    assert result.pxe is True
    assert result.unattended is False


def test_freebsd_detection(freebsd_iso: Path, rules: ClassificationRules) -> None:
    result = classify(inspect_iso(freebsd_iso), rules)
    assert result.family == "freebsd"
    assert result.handler == "freebsd_installer"


def test_unknown_media_is_not_silently_guessed(unknown_iso: Path, rules: ClassificationRules) -> None:
    result = classify(inspect_iso(unknown_iso), rules)
    assert result.family == "unknown"
    assert result.pxe is False
    assert any("unknown" in note for note in result.notes)


def test_explicit_overrides_win(unknown_iso: Path, rules: ClassificationRules) -> None:
    result = classify(inspect_iso(unknown_iso), rules, family="utility", category="diagnostics", distro="ubcd")
    assert result.family == "utility"
    assert result.category == "diagnostics"
    assert result.distro == "ubcd"


def test_unknown_family_override_is_rejected(unknown_iso: Path, rules: ClassificationRules) -> None:
    with pytest.raises(ClassificationError, match="unknown family override"):
        classify(inspect_iso(unknown_iso), rules, family="plan9")


def test_unknown_category_override_is_rejected(unknown_iso: Path, rules: ClassificationRules) -> None:
    with pytest.raises(ClassificationError, match="unknown category override"):
        classify(inspect_iso(unknown_iso), rules, category="experimental")


def test_unattended_requires_debian_family(rhel_iso: Path, rules: ClassificationRules) -> None:
    result = classify(inspect_iso(rhel_iso), rules, unattended_profiles=("trinitycore-bnet",))
    assert result.unattended is False


def test_ubuntu_editions_are_distinguished(ubuntu_desktop_iso: Path, ubuntu_server_iso: Path, rules: ClassificationRules) -> None:
    desktop = classify(inspect_iso(ubuntu_desktop_iso), rules)
    server = classify(inspect_iso(ubuntu_server_iso), rules)
    assert (desktop.distro, desktop.edition) == ("ubuntu", "desktop")
    assert (server.distro, server.edition) == ("ubuntu", "server")
    assert desktop.version == server.version == "24.04.4"
    assert desktop.arch == server.arch == "amd64"
    assert desktop.handler == server.handler == "casper_live"


def test_ubuntu_without_edition_evidence_has_no_edition(ubuntu_24043_iso: Path, ubuntu_2510_iso: Path, rules: ClassificationRules) -> None:
    assert classify(inspect_iso(ubuntu_24043_iso), rules).edition == ""
    assert classify(inspect_iso(ubuntu_2510_iso), rules).edition == ""


def test_distros_without_edition_rules_have_no_edition(debian_iso: Path, kali_iso: Path, rules: ClassificationRules) -> None:
    assert classify(inspect_iso(debian_iso), rules).edition == ""
    assert classify(inspect_iso(kali_iso), rules).edition == ""


def test_explicit_override_keeps_edition_detection(ubuntu_server_iso: Path, rules: ClassificationRules) -> None:
    result = classify(inspect_iso(ubuntu_server_iso), rules, distro="ubuntu")
    assert result.distro == "ubuntu"
    assert result.edition == "server"


def test_prepared_proxmox_media_is_flagged_for_automated_installation(
    proxmox_auto_iso: Path, proxmox_iso: Path, rules: ClassificationRules
) -> None:
    """Only an image carrying the mode file may be offered as an unattended entry."""
    prepared = classify(inspect_iso(proxmox_auto_iso), rules)
    assert prepared.handler == "proxmox_installer"
    assert prepared.auto_install is True
    assert classify(inspect_iso(proxmox_iso), rules).auto_install is False
