"""Preseed composition, ordering, override semantics and safety checks."""

from __future__ import annotations

from pathlib import Path

import pytest

from provisioning.errors import ValidationError
from provisioning.packages.manifest import load_package_files
from provisioning.preseed.compose import compose_preseed
from provisioning.preseed.validate import validate_preseed
from provisioning.profiles.load import Profile, ProfileRegistry


def profile(tmp_path: Path, fragments: list[str], packages: list[str] | None = None) -> Profile:
    files = []
    for index, body in enumerate(fragments):
        path = tmp_path / f"fragment{index}.cfg"
        path.write_text(body, encoding="utf-8")
        files.append(path)
    package_files = []
    for index, body in enumerate(packages or []):
        path = tmp_path / f"packages{index}.txt"
        path.write_text(body, encoding="utf-8")
        package_files.append(path)
    return Profile(
        id="test-profile",
        family="debian",
        label="Test",
        description="",
        preseed_files=tuple(files),
        package_files=tuple(package_files),
    )


def test_repository_profiles_compose_and_validate(registry: ProfileRegistry) -> None:
    for profile_id in registry.ids():
        item = registry.get(profile_id)
        document = compose_preseed(item, packages=load_package_files(item.package_files))
        assert validate_preseed(document) == []


def test_later_fragment_overrides_earlier(tmp_path: Path) -> None:
    item = profile(tmp_path, ["d-i time/zone string UTC\n", "d-i time/zone string Europe/Berlin\n"])
    document = compose_preseed(item)
    assert document.get("time/zone") == "Europe/Berlin"
    assert len([line for line in document.lines if line.question == "time/zone"]) == 1
    assert len(document.overrides[("d-i", "time/zone")]) == 2


def test_override_chain_is_documented_in_header(tmp_path: Path) -> None:
    item = profile(tmp_path, ["d-i time/zone string UTC\n", "d-i time/zone string Europe/Berlin\n"])
    text = compose_preseed(item).render(profile_id="test-profile")
    assert "# overridden: d-i time/zone: fragment0.cfg -> fragment1.cfg" in text


def test_pkgsel_placeholder_is_replaced(tmp_path: Path) -> None:
    item = profile(tmp_path, ["d-i pkgsel/include string injected-by-package-manifest\n"], ["sudo\ncurl\n"])
    document = compose_preseed(item, packages=load_package_files(item.package_files))
    assert document.get("pkgsel/include") == "sudo curl"


def test_pkgsel_is_injected_when_absent(tmp_path: Path) -> None:
    item = profile(tmp_path, ["d-i time/zone string UTC\n"], ["sudo\n"])
    document = compose_preseed(item, packages=load_package_files(item.package_files))
    assert document.get("pkgsel/include") == "sudo"


def test_malformed_statement_is_rejected(tmp_path: Path) -> None:
    item = profile(tmp_path, ["d-i only-two-fields\n"])
    with pytest.raises(ValidationError, match="not a preseed statement"):
        compose_preseed(item)


def test_missing_fragment_is_rejected(tmp_path: Path) -> None:
    item = Profile(
        id="x",
        family="debian",
        label="x",
        description="",
        preseed_files=(tmp_path / "absent.cfg",),
        package_files=(),
    )
    with pytest.raises(ValidationError, match="preseed fragment not found"):
        compose_preseed(item)


def test_required_questions_are_reported(tmp_path: Path) -> None:
    item = profile(tmp_path, ["d-i time/zone string UTC\n"], ["sudo\n"])
    problems = validate_preseed(compose_preseed(item))
    assert any("debian-installer/locale" in problem for problem in problems)
    assert any("mirror/http/hostname" in problem for problem in problems)


def test_plaintext_password_is_rejected(tmp_path: Path) -> None:
    item = profile(
        tmp_path,
        [
            "d-i debian-installer/locale string en_US.UTF-8\n",
            "d-i mirror/http/hostname string deb.debian.org\n",
            "d-i partman/confirm boolean true\n",
            "d-i passwd/username string admiral\n",
            "d-i passwd/user-password password hunter2\n",
        ],
        ["sudo\n"],
    )
    problems = validate_preseed(compose_preseed(item))
    assert any("plaintext secret" in problem for problem in problems)


def test_locked_password_sentinel_is_allowed(tmp_path: Path) -> None:
    item = profile(
        tmp_path,
        [
            "d-i debian-installer/locale string en_US.UTF-8\n",
            "d-i mirror/http/hostname string deb.debian.org\n",
            "d-i partman/confirm boolean true\n",
            "d-i passwd/username string admiral\n",
            "d-i passwd/user-password-crypted password !\n",
        ],
        ["sudo\n"],
    )
    assert validate_preseed(compose_preseed(item)) == []


def test_key_material_is_rejected(tmp_path: Path) -> None:
    item = profile(
        tmp_path,
        [
            "d-i debian-installer/locale string en_US.UTF-8\n",
            "d-i mirror/http/hostname string deb.debian.org\n",
            "d-i partman/confirm boolean true\n",
            "d-i passwd/username string admiral\n",
            "d-i preseed/late_command string echo ssh-ed25519 AAAAC3Nz > /root/.ssh/authorized_keys\n",
        ],
        ["sudo\n"],
    )
    problems = validate_preseed(compose_preseed(item))
    assert any("key material" in problem for problem in problems)


def test_duplicate_package_selection_is_reported(tmp_path: Path) -> None:
    item = profile(
        tmp_path,
        [
            "d-i debian-installer/locale string en_US.UTF-8\n",
            "d-i mirror/http/hostname string deb.debian.org\n",
            "d-i partman/confirm boolean true\n",
            "d-i passwd/username string admiral\n",
            "d-i pkgsel/include string sudo sudo\n",
        ],
    )
    problems = validate_preseed(compose_preseed(item))
    assert any("duplicate packages" in problem for problem in problems)


def test_every_profile_partitions_gpt_for_bios_and_uefi(repo_root: Path) -> None:
    """One recipe must install on legacy BIOS and UEFI: biosgrub + ESP + root."""
    registry = ProfileRegistry.load(repo_root)
    for profile_id in registry.ids():
        profile = registry.get(profile_id)
        document = compose_preseed(profile, packages=load_package_files(profile.package_files))
        text = document.render(profile_id=profile_id)
        recipe = next(line for line in text.splitlines() if line.startswith("d-i partman-auto/expert_recipe"))
        assert "method{ biosgrub }" in recipe, profile_id
        assert "method{ efi } format{ }" in recipe, profile_id
        assert "mountpoint{ / }" in recipe, profile_id
        assert "d-i grub-installer/bootdev string default" in text, profile_id
        assert "d-i partman-efi/non_efi_system boolean true" in text, profile_id
        assert "d-i grub-installer/force-efi-extra-removable boolean false" in text, profile_id


def test_preseed_composition_keeps_the_esp_recipe(repo_root: Path) -> None:
    """A profile fragment must not be able to drop the ESP by overriding the recipe."""
    registry = ProfileRegistry.load(repo_root)
    for profile_id in registry.ids():
        profile = registry.get(profile_id)
        document = compose_preseed(profile, packages=load_package_files(profile.package_files))
        values = [line.value for line in document.lines if line.question == "partman-auto/expert_recipe"]
        assert len(values) == 1, profile_id
        assert "method{ efi }" in values[0], profile_id


def test_partitioning_runs_without_asking_which_disk(repo_root: Path) -> None:
    """With more than one disk attached partman-auto stops for a human unless told."""
    registry = ProfileRegistry.load(repo_root)
    for profile_id in registry.ids():
        profile = registry.get(profile_id)
        document = compose_preseed(profile, packages=load_package_files(profile.package_files))
        text = document.render(profile_id=profile_id)
        assert "d-i partman-auto/disk string /dev/sda" in text, profile_id
        assert "d-i partman-auto/init_automatically_partition select regular" in text, profile_id
