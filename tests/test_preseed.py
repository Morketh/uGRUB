"""Preseed composition, ordering, override semantics and safety checks."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from provisioning.errors import ValidationError
from provisioning.packages.manifest import load_package_files
from provisioning.preseed.compose import compose_preseed
from provisioning.preseed.validate import validate_preseed
from provisioning.profiles.load import Profile, ProfileRegistry

REPO_ROOT = Path(__file__).resolve().parents[1]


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


def test_crypted_password_is_accepted(tmp_path: Path) -> None:
    """A crypt(3) hash is not a recoverable secret and must compose."""
    item = profile(
        tmp_path,
        [
            "d-i debian-installer/locale string en_US.UTF-8\n",
            "d-i mirror/http/hostname string deb.debian.org\n",
            "d-i partman/confirm boolean true\n",
            "d-i passwd/username string admiral\n",
            "d-i passwd/user-password-crypted password $6$testsalt$testhashadmiral\n",
        ],
        ["sudo\n"],
    )
    assert validate_preseed(compose_preseed(item)) == []


def test_plaintext_password_in_a_password_question_is_rejected(tmp_path: Path) -> None:
    """A literal password in a `password` type question is unsafe to serve."""
    item = profile(
        tmp_path,
        [
            "d-i debian-installer/locale string en_US.UTF-8\n",
            "d-i mirror/http/hostname string deb.debian.org\n",
            "d-i partman/confirm boolean true\n",
            "d-i passwd/username string admiral\n",
            "d-i passwd/user-password-crypted password hunter2\n",
        ],
        ["sudo\n"],
    )
    problems = validate_preseed(compose_preseed(item))
    assert any("crypt(3) hash" in problem for problem in problems)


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


def test_trinitycore_profile_matches_the_working_build(repo_root: Path) -> None:
    """The shipped profile must compose to the preseed that installs this VM."""
    registry = ProfileRegistry.load(repo_root)
    item = registry.get("trinitycore-bnet")
    document = compose_preseed(item, packages=load_package_files(item.package_files))
    assert validate_preseed(document) == []
    text = document.render(profile_id=item.id)

    assert "d-i netcfg/get_hostname string trinitycore-bnet" in text
    assert "d-i time/zone string America/Boise" in text
    assert "d-i partman-auto/method string lvm" in text
    assert "d-i partman-auto/choose_recipe select atomic" in text
    assert "d-i passwd/user-password-crypted password $6$" in text
    assert "tasksel tasksel/first multiselect standard, ssh-server" in text


def test_trinitycore_packages_are_one_statement(repo_root: Path) -> None:
    """d-i does not continue a value across a backslash break, so keep one line."""
    registry = ProfileRegistry.load(repo_root)
    item = registry.get("trinitycore-bnet")
    document = compose_preseed(item, packages=load_package_files(item.package_files))
    value = document.get("pkgsel/include")
    assert value is not None
    assert "\\" not in value
    for package in ("build-essential", "cmake", "docker.io", "default-libmysqlclient-dev", "qemu-guest-agent"):
        assert package in value.split()


def test_trinitycore_late_command_runs_both_halves(repo_root: Path) -> None:
    """d-i keeps only the last late_command, so Tailscale and the extra user share one."""
    registry = ProfileRegistry.load(repo_root)
    item = registry.get("trinitycore-bnet")
    document = compose_preseed(item, packages=load_package_files(item.package_files))
    commands = [line.value for line in document.lines if line.question == "preseed/late_command"]
    assert len(commands) == 1
    command = commands[0]
    assert "pkgs.tailscale.com" in command
    assert "apt-get install -y tailscale" in command
    assert "id -u zaine >/dev/null 2>&1 || useradd -m -s /bin/bash zaine" in command
    assert "usermod -aG sudo zaine" in command
    assert "chpasswd -e" in command
    assert "<<" not in command
    assert "\n" not in command


def test_trinitycore_preseed_has_no_parse_hostile_lines(repo_root: Path) -> None:
    """Every composed statement must be one line the installer can read."""
    registry = ProfileRegistry.load(repo_root)
    item = registry.get("trinitycore-bnet")
    text = compose_preseed(item, packages=load_package_files(item.package_files)).render(profile_id=item.id)
    for number, line in enumerate(text.splitlines(), start=1):
        if not line or line.startswith("#"):
            continue
        assert "\\" not in line, f"line {number}: backslash continuation"
        assert len(line.split()) >= 3, f"line {number}: not a statement: {line!r}"


def test_secret_tokens_are_resolved_from_the_environment(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """Values come from the out-of-band file, never from the repository."""
    from provisioning.preseed.secrets import resolve

    secrets_file = tmp_path / "secrets.toml"
    secrets_file.write_text('[secrets]\nexample_password_hash = "$6$salt$value"\n', encoding="utf-8")
    monkeypatch.setenv("UGRUB_SECRETS", str(secrets_file))
    from provisioning.preseed.secrets import load_secrets

    values = load_secrets()
    assert resolve("password {{secret:example_password_hash}}", values) == "password $6$salt$value"


def test_missing_secret_names_the_secret_and_not_the_value(tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    """A build must fail loudly rather than serve a placeholder."""
    from provisioning.errors import ValidationError
    from provisioning.preseed.secrets import resolve

    monkeypatch.setenv("UGRUB_SECRETS", str(tmp_path / "absent.toml"))
    with pytest.raises(ValidationError, match="example_password_hash"):
        resolve("password {{secret:example_password_hash}}", {}, where="profile: passwd/user-password-crypted")


def test_repository_carries_no_password_hashes() -> None:
    """Crypt(3) hashes must never be committed again."""
    forbidden = re.compile(r"\$(1|2a|2b|2y|5|6|gy|y)\$[A-Za-z0-9./]{8,}")
    offenders: list[str] = []
    for root in (REPO_ROOT / "profiles", REPO_ROOT / "config", REPO_ROOT / "docs"):
        for path in root.rglob("*"):
            if path.is_file() and path.suffix in {".cfg", ".toml", ".md", ".txt"}:
                text = path.read_text(encoding="utf-8", errors="ignore")
                for line in text.splitlines():
                    if forbidden.search(line) and "passwd" in line.lower() or (forbidden.search(line) and "chpasswd" in line):
                        offenders.append(f"{path}: {line.strip()[:40]}")
    assert offenders == [], offenders


def test_trinitycore_profile_resolves_secrets(repo_root: Path, preseed_secrets: Path) -> None:
    """The shipped profile composes only when the secrets file supplies the hashes."""
    registry = ProfileRegistry.load(repo_root)
    item = registry.get("trinitycore-bnet")
    document = compose_preseed(item, packages=load_package_files(item.package_files))
    text = document.render(profile_id=item.id)
    assert "{{secret:" not in text
    assert "$6$testsalt$testhashadmiral" in text
    assert "$6$testsalt$testhashzaine" in text


def test_accounts_snippet_creates_extra_users_in_sudo(tmp_path: Path) -> None:
    """Extra accounts are created, authorised for sudo and given their hash."""
    from provisioning.preseed.secrets import accounts_snippet

    snippet = accounts_snippet({"zaine": "$6$salt$hash", "ops": "$6$salt$hash2"}, primary="admiral")
    assert "id -u ops >/dev/null 2>&1 || useradd -m -s /bin/bash ops" in snippet
    assert "id -u zaine >/dev/null 2>&1 || useradd -m -s /bin/bash zaine" in snippet
    assert snippet.count("usermod -aG sudo") == 2
    assert "echo 'zaine:$6$salt$hash' > /target/tmp/zaine.pwhash" in snippet
    assert "in-target sh -c 'chpasswd -e < /tmp/zaine.pwhash && rm -f /tmp/zaine.pwhash'" in snippet
    # A pipe into in-target corrupts its debconf channel; the hash must not be
    # on stdin of an in-target invocation.
    assert "| in-target" not in snippet


def test_account_creation_is_idempotent() -> None:
    """A second finish-install pass must not fail the run.

    d-i re-enters the menu whenever a step reports itself unconfigured, and finish-install
    then runs the late_command again. A bare `useradd` exits 9 on that second pass, which
    failed finish-install again and left the installer looping in its own menu instead of
    finishing the install.
    """
    from provisioning.preseed.secrets import accounts_snippet

    snippet = accounts_snippet({"zaine": "$6$salt$hash"}, primary="admiral")
    assert "useradd -m -s /bin/bash zaine" in snippet
    assert "||" in snippet, "account creation must tolerate an account that already exists"
    assert "id -u zaine" in snippet, "the guard must test for the account first"


def test_accounts_snippet_never_recreates_the_installer_user() -> None:
    """The installer already creates its own account; only sudo membership is added."""
    from provisioning.preseed.secrets import accounts_snippet

    snippet = accounts_snippet({"admiral": "$6$salt$hash"}, primary="admiral")
    assert "useradd" not in snippet
    assert "chpasswd" not in snippet
    assert "in-target usermod -aG sudo admiral" in snippet


def test_server_profile_is_a_plain_server(repo_root: Path) -> None:
    """The server profile drops the build toolchain and keeps management tooling."""
    registry = ProfileRegistry.load(repo_root)
    item = registry.get("server")
    document = compose_preseed(item, packages=load_package_files(item.package_files), users={"zaine": "$6$salt$hash"})
    assert validate_preseed(document) == []
    packages = (document.get("pkgsel/include") or "").split()
    assert "git" not in packages and "git-lfs" not in packages
    assert "cmake" not in packages and "build-essential" not in packages
    for tool in ("rsync", "tmux", "jq", "net-tools", "tcpdump", "lsof", "python3-venv"):
        assert tool in packages
    assert "{{accounts}}" not in document.render(profile_id=item.id)
    assert "usermod -aG sudo zaine" in document.render(profile_id=item.id)


def test_accounts_token_replaces_with_the_configured_users(repo_root: Path) -> None:
    """Every profile using {{accounts}} gets one block per configured account."""
    registry = ProfileRegistry.load(repo_root)
    item = registry.get("server")
    document = compose_preseed(item, packages=load_package_files(item.package_files), users={"alpha": "$6$s$h", "beta": "$6$s$h"})
    command = document.get("preseed/late_command") or ""
    assert "id -u alpha >/dev/null 2>&1 || useradd -m -s /bin/bash alpha" in command
    assert "id -u beta >/dev/null 2>&1 || useradd -m -s /bin/bash beta" in command


PARTITIONING_KEYS = (
    "partman-auto/method",
    "partman-auto/choose_recipe",
    "partman-auto/disk",
    "partman-auto/init_automatically_partition",
    "partman-efi/non_efi_system",
    "grub-installer/bootdev",
    "grub-installer/only_debian",
    "grub-installer/with_other_os",
)


def test_partitioning_fragment_is_shared_and_first(repo_root: Path) -> None:
    """Both Debian profiles take partitioning from the one shared fragment."""
    registry = ProfileRegistry.load(repo_root)
    shared = repo_root / "profiles" / "debian" / "partitioning.cfg"
    for profile_id in registry.ids():
        profile = registry.get(profile_id)
        assert profile.preseed_files[0] == shared, profile_id
    assert registry.ids() == ["server", "trinitycore-bnet"]


def test_profiles_delegate_partitioning_to_the_installer(repo_root: Path) -> None:
    """LVM + atomic recipe, with no preseeded recipe or label of our own.

    A preseeded expert_recipe (or a preseeded label) applies to both firmwares
    and would override the firmware-specific recipe and label d-i selects from
    archdetect, which is the regression this guards against.
    """
    registry = ProfileRegistry.load(repo_root)
    for profile_id in registry.ids():
        profile = registry.get(profile_id)
        document = compose_preseed(profile, packages=load_package_files(profile.package_files))
        assert document.get("partman-auto/method") == "lvm", profile_id
        assert document.get("partman-auto/choose_recipe") == "atomic", profile_id
        assert document.get("partman-auto/expert_recipe") is None, profile_id
        assert document.get("partman-partitioning/choose_label") is None, profile_id
        assert document.get("partman-partitioning/default_label") is None, profile_id


def test_install_disk_is_pinned_so_a_second_disk_cannot_prompt(repo_root: Path) -> None:
    """An unattended run must not stop at "which disk should be partitioned?".

    partman-auto only acts on its own when the machine has exactly one disk; the
    test VM carries a second disk, and without this key the installer waited at a
    question while the syslog went silent. The pin lives in the shared fragment so
    every profile inherits it.
    """
    registry = ProfileRegistry.load(repo_root)
    for profile_id in registry.ids():
        profile = registry.get(profile_id)
        document = compose_preseed(profile, packages=load_package_files(profile.package_files))
        assert document.get("partman-auto/disk") == "/dev/sda", profile_id
        assert document.get("partman-auto/init_automatically_partition") == "regular", profile_id
        assert document.get("partman-auto-lvm/new_vg_name") == "ugrub-vg", profile_id
        # An unattended run cannot answer apt-setup's "Cannot access repository"
        # prompt, and an archived snapshot has no usable security or -updates suite.
        assert document.get("apt-setup/services-select") == "none", profile_id


def test_every_profile_pins_the_same_package_state(repo_root: Path) -> None:
    """Profiles must resolve packages from the same archive snapshot.

    The live trixie pool replaced python3.13 with a build whose postinst segfaults
    here; drifting back to it silently breaks pkgsel, so the mirror is part of the
    contract and not a per-profile preference.
    """
    registry = ProfileRegistry.load(repo_root)
    seen: dict[str, set[str | None]] = {}
    for profile_id in registry.ids():
        profile = registry.get(profile_id)
        document = compose_preseed(profile, packages=load_package_files(profile.package_files))
        for key in ("mirror/http/hostname", "mirror/http/directory", "apt-setup/services-select"):
            seen.setdefault(key, set()).add(document.get(key))
    for key, values in seen.items():
        assert len(values) == 1, f"{key}: {values}"
        assert None not in values, f"{key} is not preseeded"


def test_uefi_and_bootloader_keys_are_preseeded(repo_root: Path) -> None:
    """The EFI escape hatch and the bootloader device are set for both profiles."""
    registry = ProfileRegistry.load(repo_root)
    for profile_id in registry.ids():
        profile = registry.get(profile_id)
        document = compose_preseed(profile, packages=load_package_files(profile.package_files))
        assert document.get("partman-efi/non_efi_system") == "true", profile_id
        assert document.get("grub-installer/bootdev") == "default", profile_id


def test_every_partitioning_key_is_identical_across_profiles(repo_root: Path) -> None:
    """Firmware handling must not drift between profiles."""
    registry = ProfileRegistry.load(repo_root)
    values: dict[str, list[str | None]] = {key: [] for key in PARTITIONING_KEYS}
    for profile_id in registry.ids():
        profile = registry.get(profile_id)
        document = compose_preseed(profile, packages=load_package_files(profile.package_files))
        for key in PARTITIONING_KEYS:
            values[key].append(document.get(key))
    for key, seen in values.items():
        assert len(set(seen)) == 1, f"{key}: {seen}"


def test_no_profile_fragment_prescribes_a_partition_layout(repo_root: Path) -> None:
    """No fragment may reintroduce an expert recipe or a fixed boot partition."""
    registry = ProfileRegistry.load(repo_root)
    forbidden = ("partman-auto/expert_recipe", "method{ efi }", "method{ biosgrub }", "mountpoint{ /boot/efi }")
    for profile_id in registry.ids():
        for path in registry.get(profile_id).preseed_files:
            statements = "\n".join(line.split("#", 1)[0] for line in path.read_text(encoding="utf-8").splitlines())
            for token in forbidden:
                assert token not in statements, f"{path} contains {token}"


def test_generated_partitioning_is_installer_owned(repo_root: Path) -> None:
    """The served preseed carries the delegation, not a layout of its own."""
    registry = ProfileRegistry.load(repo_root)
    for profile_id in registry.ids():
        profile = registry.get(profile_id)
        text = compose_preseed(profile, packages=load_package_files(profile.package_files)).render(profile_id=profile_id)
        assert "d-i partman-auto/method string lvm" in text
        assert "d-i partman-auto/choose_recipe select atomic" in text
        assert "expert_recipe" not in text
        assert "d-i partman-efi/non_efi_system boolean true" in text
        assert "d-i grub-installer/bootdev string default" in text
