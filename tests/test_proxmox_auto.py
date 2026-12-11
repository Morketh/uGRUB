"""Proxmox auto-install: answer generation, validation, publishing and ISO preparation.

The last two tests run the real ``proxmox-auto-install-assistant``: they skip on a host
that does not have proxmox-installer-common, and they are the only proof that the schema
we emit and the filter syntax we accept are the tool's, not our guess at them.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tomllib
from pathlib import Path

import pytest

from provisioning.cli import EXIT_INVALID, EXIT_OK, main
from provisioning.errors import ProvisioningError, ValidationError
from provisioning.media import proxmox
from provisioning.workspace import Workspace

HOST = "192.168.2.104"  # pinned by the fixed_host_address fixture
HASH = "$6$ugrubsalt$Zx9uq3Vn0T5Hn6mYb1sJ2kL4pQ7rS8tU9vW0xY1zA2bC3dE4fG5hI6jK7lM8nO9p"
URL = f"http://{HOST}/preseed/proxmox/answer.toml"
REAL = shutil.which(proxmox.ASSISTANT)
needs_assistant = pytest.mark.skipif(REAL is None, reason="proxmox-auto-install-assistant is not installed here")


def config(**overrides: object) -> proxmox.AnswerConfig:
    """Build a configuration with a throwaway hash and filters, unless overridden."""
    data: dict[str, object] = {
        "root_password_hash": HASH,
        "fqdn": "tc9.thecollective.invalid",
        "disk_filter": (("ID_SERIAL", "*QM00013*"), ("ID_BUS", "ata")),
    }
    data.update(overrides)
    return proxmox.AnswerConfig(**data)  # type: ignore[arg-type]


def fake_assistant(
    tmp_path: Path,
    *,
    rc: int = 0,
    stdout: str = "",
    stderr: str = "",
    writes_output: bool = False,
    copies_input: bool = False,
) -> Path:
    """Stand-in for the assistant that records the argv it was given.

    ``copies_input`` makes ``prepare-iso`` copy its input image to ``--output``, so the
    staged media path can be exercised against a real (fixture) ISO.
    """
    script = tmp_path / "bin" / proxmox.ASSISTANT
    script.parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "stdout.txt").write_text(stdout, encoding="utf-8")
    (tmp_path / "stderr.txt").write_text(stderr, encoding="utf-8")
    # --output is not the last argument (--tmp follows it), so the stand-in has to
    # find it the way a real tool would.
    finder = 'out=""; prev=""; for a in "$@"; do [ "$prev" = "--output" ] && out="$a"; prev="$a"; done'
    action = f'{finder}; printf "prepared\\n" > "$out"'
    if copies_input:
        action = f'{finder}; cp "$2" "$out"'
    script.write_text(
        "#!/bin/sh\n"
        f"LOG={script.parent / 'calls.log'}\n"
        f"OUT={tmp_path / 'stdout.txt'}\n"
        f"ERR={tmp_path / 'stderr.txt'}\n"
        'printf "%s\\n" "$*" >> "$LOG"\n'
        'case "$1" in\n'
        '  prepare-iso) if [ '
        + ("1" if writes_output or copies_input else "0")
        + f" = 1 ]; then {action}; fi ;;\n"
        "esac\n"
        'cat "$OUT"\n'
        'cat "$ERR" >&2\n'
        f"exit {rc}\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def calls(script: Path) -> list[str]:
    """Return the argv lines the fake assistant recorded."""
    log = script.parent / "calls.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def run_cli(repo_root: Path, root: Path, argv: list[str]) -> int:
    """Invoke the CLI against a temporary store."""
    return main(["--repo", str(repo_root), "--root", str(root), "provision", "proxmox-auto", *argv])


# --------------------------------------------------------------------------- #
# generated answer files
# --------------------------------------------------------------------------- #
def test_render_produces_a_dhcp_filtered_answer_file() -> None:
    document = tomllib.loads(proxmox.render_answer(config()))
    assert document["global"]["fqdn"] == "tc9.thecollective.invalid"
    assert document["global"]["timezone"] == "UTC"
    assert document["global"]["root-password-hashed"] == HASH
    assert document["network"] == {"source": "from-dhcp"}
    assert document["disk-setup"] == {
        "filesystem": "ext4",
        "filter": {"ID_SERIAL": "*QM00013*", "ID_BUS": "ata"},
        "filter-match": "all",
    }
    # No hardware identifier is baked in: the disk is chosen on the target.
    assert "disk-list" not in document["disk-setup"]


def test_render_explicit_disk_static_network_zfs_and_keys() -> None:
    document = tomllib.loads(
        proxmox.render_answer(
            config(
                disk_filter=(),
                disk_list=("/dev/sdb",),
                network_source="from-answer",
                cidr="192.168.2.50/24",
                gateway="192.168.2.1",
                dns="192.168.2.1",
                nic_filter=(("ID_NET_NAME", "en*"),),
                filesystem="zfs",
                zfs_raid="RAID1",
                ssh_keys=("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITEST smoke@test",),
            )
        )
    )
    assert document["disk-setup"]["disk-list"] == ["/dev/sdb"]
    assert document["disk-setup"]["zfs"] == {"raid": "RAID1"}
    assert document["network"]["filter"] == {"ID_NET_NAME": "en*"}
    assert document["network"]["dns"] == "192.168.2.1"
    assert document["global"]["root-ssh-keys"]


def test_describe_never_names_the_credential() -> None:
    text = "\n".join(proxmox.describe(config()))
    assert HASH not in text
    assert "crypt hash $6$" in text
    assert "ID_SERIAL=*QM00013*" in text


def test_plaintext_password_is_refused() -> None:
    with pytest.raises(ValidationError, match="openssl passwd -6"):
        proxmox.render_answer(config(root_password_hash="hunter2"))


def test_disk_selection_must_be_exactly_one_of_list_and_filter() -> None:
    with pytest.raises(ValidationError, match="not both"):
        proxmox.render_answer(config(disk_list=("/dev/sda",)))
    with pytest.raises(ValidationError, match="no disk selected"):
        proxmox.render_answer(config(disk_filter=()))


def test_disk_paths_and_filter_keys_are_checked() -> None:
    with pytest.raises(ValidationError, match="device path"):
        proxmox.render_answer(config(disk_filter=(), disk_list=("sda",)))
    with pytest.raises(ValidationError, match="UDEV property name"):
        proxmox.render_answer(config(disk_filter=(("serial", "*x*"),)))
    with pytest.raises(ValidationError, match="unusable value"):
        proxmox.render_answer(config(disk_filter=(("ID_SERIAL", '"x"'),)))


def test_static_network_needs_address_resolvers_and_interface() -> None:
    for missing, message in (
        ({"cidr": ""}, "--cidr"),
        ({"cidr": "192.168.2.50/24", "gateway": ""}, "--gateway"),
        ({"cidr": "192.168.2.50/24", "gateway": "192.168.2.1"}, "--dns"),
        (
            {"cidr": "192.168.2.50/24", "gateway": "192.168.2.1", "dns": "192.168.2.1"},
            "--nic-filter",
        ),
    ):
        with pytest.raises(ValidationError, match=message):
            proxmox.render_answer(config(network_source="from-answer", **missing))


def test_schema_required_values_are_checked_before_the_tool_sees_them() -> None:
    with pytest.raises(ValidationError, match="fully qualified"):
        proxmox.render_answer(config(fqdn="pve"))
    with pytest.raises(ValidationError, match="mailto"):
        proxmox.render_answer(config(mailto="root"))
    with pytest.raises(ValidationError, match="ssh key"):
        proxmox.render_answer(config(ssh_keys=("not-a-key",)))
    with pytest.raises(ValidationError, match="raid level"):
        proxmox.render_answer(config(filesystem="zfs"))


# --------------------------------------------------------------------------- #
# lifecycle: validate, save, publish
# --------------------------------------------------------------------------- #
def test_check_answer_validates_a_private_temporary_copy_and_removes_it(tmp_path: Path) -> None:
    script = fake_assistant(tmp_path)
    directory = tmp_path / "answers"
    proxmox.check_answer(proxmox.render_answer(config()), directory, assistant=str(script))
    assert calls(script)[0].startswith("validate-answer ")
    assert sorted(path.name for path in directory.iterdir()) == []  # nothing left behind
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700


def test_check_answer_keeps_nothing_when_the_tool_rejects_it(tmp_path: Path) -> None:
    script = fake_assistant(tmp_path, rc=1, stderr="Error: Found issues in the answer file.\n")
    directory = tmp_path / "answers"
    with pytest.raises(ProvisioningError, match="Found issues"):
        proxmox.check_answer(proxmox.render_answer(config()), directory, assistant=str(script))
    assert list(directory.iterdir()) == []


def test_saved_copy_is_restrictive(tmp_path: Path) -> None:
    path = proxmox.save_answer(tmp_path / "answers" / "answer.toml", "text")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert path.read_text(encoding="utf-8") == "text"


def test_publish_answer_lands_in_the_served_preseed_tree(workspace: Workspace, tmp_path: Path) -> None:
    answer = proxmox.save_answer(tmp_path / "a.toml", "x")
    published = proxmox.publish_answer(
        workspace, answer, name="answer", http_base="192.168.2.210", preseed_prefix="/preseed"
    )
    assert published.path == workspace.root / "preseed" / "proxmox" / "answer.toml"
    # nginx runs unprivileged in its container; anything narrower is a 403.
    assert stat.S_IMODE(published.path.stat().st_mode) == 0o644
    assert published.url == "http://192.168.2.210/preseed/proxmox/answer.toml"


def test_publish_answer_rejects_a_name_that_escapes_the_tree(workspace: Workspace, tmp_path: Path) -> None:
    answer = proxmox.save_answer(tmp_path / "a.toml", "x")
    with pytest.raises(ValidationError):
        proxmox.publish_answer(workspace, answer, name="../../etc/passwd", http_base="h", preseed_prefix="/preseed")


def test_missing_assistant_is_reported_as_installation_advice(tmp_path: Path) -> None:
    path = proxmox.save_answer(tmp_path / "a.toml", "x")
    with pytest.raises(ProvisioningError, match="install proxmox-installer-common"):
        proxmox.validate_answer(path, assistant="no-such-proxmox-tool")


# --------------------------------------------------------------------------- #
# ISO preparation
# --------------------------------------------------------------------------- #
def test_prepare_iso_pins_http_fetch_and_the_answer_url(tmp_path: Path, proxmox_iso: Path) -> None:
    script = fake_assistant(tmp_path)
    output = tmp_path / "proxmox-ve_9.1-1-auto.iso"
    proxmox.prepare_iso(proxmox_iso, output, url=URL, assistant=str(script))
    # --tmp is forced next to the output: the tool's default is the source ISO's
    # directory, and the ISO repository is read-only.
    assert calls(script) == [
        f"prepare-iso {proxmox_iso} --fetch-from http --url {URL} --output {output} --tmp {output.parent}"
    ]


def test_inspect_prepared_requires_the_expected_url(tmp_path: Path, proxmox_iso: Path) -> None:
    good = fake_assistant(tmp_path / "good", stdout=f"Auto-install: http\nURL: {URL}\n")
    assert URL in proxmox.inspect_prepared(proxmox_iso, url=URL, assistant=str(good))
    other = fake_assistant(tmp_path / "other", stdout="Auto-install: http\nURL: http://elsewhere/a.toml\n")
    with pytest.raises(ValidationError):
        proxmox.inspect_prepared(proxmox_iso, url=URL, assistant=str(other))


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def test_cli_generate_only_writes_the_operator_copy_and_nothing_else(
    repo_root: Path, workspace: Workspace, proxmox_iso: Path, tmp_path: Path, monkeypatch, capsys
) -> None:
    script = fake_assistant(tmp_path)
    monkeypatch.setenv("PATH", f"{script.parent}{os.pathsep}{os.environ['PATH']}")
    save_dir = tmp_path / "answers"
    code = run_cli(
        repo_root,
        workspace.root,
        [
            "--iso", str(proxmox_iso), "--save-dir", str(save_dir), "--generate-only",
            "--root-password-hash", HASH, "--fqdn", "tc9.thecollective.invalid",
            "--disk-filter", "ID_SERIAL=*QM00013*",
        ],
    )
    out = capsys.readouterr().out
    saved = save_dir / "answer.toml"
    assert code == EXIT_OK
    assert saved.is_file()
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    assert HASH not in out
    assert not (workspace.root / "preseed" / "proxmox").exists()
    assert not (workspace.root / "incoming").exists()
    assert len(calls(script)) == 1
    assert calls(script)[0].startswith("validate-answer ")


def test_cli_refuses_to_generate_without_the_hash(
    repo_root: Path, workspace: Workspace, proxmox_iso: Path, tmp_path: Path, monkeypatch, capsys
) -> None:
    script = fake_assistant(tmp_path)
    monkeypatch.setenv("PATH", f"{script.parent}{os.pathsep}{os.environ['PATH']}")
    code = run_cli(
        repo_root, workspace.root, ["--iso", str(proxmox_iso), "--save-dir", str(tmp_path / "a"), "--disk", "/dev/sda"]
    )
    assert code == EXIT_INVALID
    assert "root password hash" in capsys.readouterr().err
    assert calls(script) == []


def test_cli_hash_file_keeps_the_credential_off_the_command_line(
    repo_root: Path, workspace: Workspace, proxmox_iso: Path, tmp_path: Path, monkeypatch, capsys
) -> None:
    script = fake_assistant(tmp_path)
    monkeypatch.setenv("PATH", f"{script.parent}{os.pathsep}{os.environ['PATH']}")
    hash_file = tmp_path / "root.hash"
    hash_file.write_text(HASH + "\n", encoding="utf-8")
    code = run_cli(
        repo_root,
        workspace.root,
        [
            "--iso", str(proxmox_iso), "--save-dir", str(tmp_path / "answers"), "--generate-only",
            "--root-password-hash-file", str(hash_file), "--disk", "/dev/sda",
        ],
    )
    assert code == EXIT_OK
    saved = (tmp_path / "answers" / "answer.toml").read_text(encoding="utf-8")
    assert HASH in saved  # the schema wants the hash; it just never goes through argv
    assert HASH not in capsys.readouterr().out


def test_cli_dry_run_publishes_nothing(
    repo_root: Path, workspace: Workspace, proxmox_iso: Path, tmp_path: Path, monkeypatch, capsys
) -> None:
    script = fake_assistant(tmp_path)
    monkeypatch.setenv("PATH", f"{script.parent}{os.pathsep}{os.environ['PATH']}")
    save_dir = tmp_path / "answers"
    code = run_cli(
        repo_root,
        workspace.root,
        [
            "--iso", str(proxmox_iso), "--save-dir", str(save_dir), "--dry-run",
            "--root-password-hash", HASH, "--disk-filter", "ID_SERIAL=*QM*",
        ],
    )
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "not saved" in out
    assert URL in out
    assert not save_dir.exists()
    assert not (workspace.root / "preseed" / "proxmox").exists()


def test_cli_full_run_publishes_prepares_and_never_prints_the_hash(
    repo_root: Path, workspace: Workspace, proxmox_iso: Path, tmp_path: Path, monkeypatch, capsys
) -> None:
    script = fake_assistant(tmp_path, stdout=f"Auto-install: http\nURL: {URL}\n", writes_output=True)
    monkeypatch.setenv("PATH", f"{script.parent}{os.pathsep}{os.environ['PATH']}")
    save_dir = tmp_path / "answers"
    code = run_cli(
        repo_root,
        workspace.root,
        [
            "--iso", str(proxmox_iso), "--save-dir", str(save_dir),
            "--root-password-hash", HASH, "--fqdn", "tc9.thecollective.invalid",
            "--disk-filter", "ID_SERIAL=*QM*",
        ],
    )
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert (workspace.root / "preseed" / "proxmox" / "answer.toml").is_file()
    assert (workspace.root / "incoming" / "proxmox-ve_9.1-1-auto.iso").is_file()
    assert HASH not in out
    assert "published " in out
    assert calls(script)[0].startswith("validate-answer ")
    assert calls(script)[1].startswith("prepare-iso ")


def test_cli_answer_mode_uses_the_file_verbatim(
    repo_root: Path, workspace: Workspace, proxmox_iso: Path, tmp_path: Path, monkeypatch, capsys
) -> None:
    script = fake_assistant(tmp_path, stdout=f"Auto-install: http\nURL: {URL}\n", writes_output=True)
    monkeypatch.setenv("PATH", f"{script.parent}{os.pathsep}{os.environ['PATH']}")
    answer = proxmox.save_answer(tmp_path / "hand.toml", proxmox.render_answer(config()))
    code = run_cli(
        repo_root,
        workspace.root,
        ["--iso", str(proxmox_iso), "--answer", str(answer), "--out", str(tmp_path / "out.iso")],
    )
    assert code == EXIT_OK
    assert (workspace.root / "preseed" / "proxmox" / "answer.toml").read_text(encoding="utf-8") == answer.read_text(
        encoding="utf-8"
    )


def test_cli_stage_stages_the_prepared_media_and_rebuilds_the_menu(
    repo_root: Path, workspace: Workspace, proxmox_iso: Path, tmp_path: Path, monkeypatch, capsys
) -> None:
    script = fake_assistant(tmp_path, stdout=f"Auto-install: http\nURL: {URL}\n", copies_input=True)
    monkeypatch.setenv("PATH", f"{script.parent}{os.pathsep}{os.environ['PATH']}")
    code = run_cli(
        repo_root,
        workspace.root,
        [
            "--iso", str(proxmox_iso), "--save-dir", str(tmp_path / "answers"), "--stage",
            "--root-password-hash", HASH, "--fqdn", "tc9.thecollective.invalid",
            "--disk-filter", "ID_SERIAL=*QM*",
        ],
    )
    out = capsys.readouterr().out
    assert code == EXIT_OK
    staged = workspace.root / "media" / "pxe" / "production" / "proxmox" / "proxmox-9.1-amd64"
    assert (staged / "payload" / "linux26").is_file()
    # The existing handler embeds the prepared ISO in the initrd, unchanged: the first
    # cpio member is the image itself, ahead of the original archive.
    embedded = subprocess.run(
        ["zstd", "-dc", str(staged / "payload" / "initrd.img")], capture_output=True, check=True
    ).stdout
    assert b"proxmox.iso" in embedded[:512]
    assert len(embedded) > proxmox_iso.stat().st_size
    assert "staged " in out
    assert (workspace.root / "generated" / "pxe" / "uefi" / "menu" / "production-proxmox-proxmox-9-1-amd64.cfg").is_file()


def test_cli_rejects_an_image_that_is_not_proxmox(
    repo_root: Path, workspace: Workspace, debian_iso: Path, tmp_path: Path, monkeypatch, capsys
) -> None:
    script = fake_assistant(tmp_path)
    monkeypatch.setenv("PATH", f"{script.parent}{os.pathsep}{os.environ['PATH']}")
    code = run_cli(
        repo_root, workspace.root, ["--iso", str(debian_iso), "--root-password-hash", HASH, "--disk", "/dev/sda"]
    )
    assert code == EXIT_INVALID
    assert "not a Proxmox installer image" in capsys.readouterr().err
    assert calls(script) == []  # refused before the tool or the store was touched


# --------------------------------------------------------------------------- #
# the real assistant
# --------------------------------------------------------------------------- #
@needs_assistant
def test_real_assistant_accepts_the_generated_answer(tmp_path: Path) -> None:
    path = proxmox.save_answer(tmp_path / "answer.toml", proxmox.render_answer(config()))
    proxmox.validate_answer(path)  # raises ProvisioningError if the schema disagrees
    static = proxmox.save_answer(
        tmp_path / "static.toml",
        proxmox.render_answer(
            config(
                network_source="from-answer",
                cidr="192.168.2.50/24",
                gateway="192.168.2.1",
                dns="192.168.2.1",
                nic_filter=(("ID_NET_NAME", "en*"),),
                filesystem="zfs",
                zfs_raid="RAID1",
            )
        ),
    )
    proxmox.validate_answer(static)


@needs_assistant
def test_real_device_info_agrees_with_device_match() -> None:
    info = subprocess.run([proxmox.ASSISTANT, "device-info", "--type", "disk"], capture_output=True, text=True)
    assert info.returncode == 0, info.stderr
    disks = json.loads(info.stdout).get("disks") or {}
    if not disks:
        pytest.skip("this host reports no disks")
    name, properties = next(iter(disks.items()))
    serial = properties.get("ID_SERIAL")
    if not serial:
        pytest.skip("first disk carries no ID_SERIAL")
    matched = subprocess.run(
        [proxmox.ASSISTANT, "device-match", "disk", f"ID_SERIAL={serial}"], capture_output=True, text=True
    )
    assert matched.returncode == 0, matched.stderr
    assert json.loads(matched.stdout) == [name]
