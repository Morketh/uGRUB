"""CLI contract: commands, exit codes, dry-run and error handling."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from provisioning.cli import EXIT_ERROR, EXIT_INVALID, EXIT_OK, build_parser, main


def run(argv: list[str], capsys) -> tuple[int, str, str]:  # noqa: ANN001
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_parser_requires_provision_subcommand() -> None:
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args([])


def test_help_exits_zero(capsys) -> None:  # noqa: ANN001
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0


def test_provision_help_lists_commands(capsys) -> None:  # noqa: ANN001
    with pytest.raises(SystemExit):
        main(["provision", "--help"])
    out = capsys.readouterr().out
    for command in ("inspect", "add-media", "remove-media", "list-media", "list-profiles", "add-profile", "validate", "build-menu", "deploy"):
        assert command in out


def test_inspect_json_output(repo_root: Path, debian_iso: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    code, out, _ = run(["--repo", str(repo_root), "--root", str(tmp_path / "state"), "provision", "inspect", "--iso", str(debian_iso), "--json"], capsys)
    assert code == EXIT_OK
    payload = json.loads(out)
    assert payload["classification"]["family"] == "debian"
    assert payload["payloads"]["kernel"] == "install.amd/vmlinuz"


def test_inspect_category_override(repo_root: Path, unknown_iso: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    code, out, _ = run(
        [
            "--repo",
            str(repo_root),
            "--root",
            str(tmp_path / "state"),
            "provision",
            "inspect",
            "--iso",
            str(unknown_iso),
            "--family",
            "utility",
            "--category",
            "diagnostics",
            "--json",
        ],
        capsys,
    )
    assert code == EXIT_OK
    payload = json.loads(out)
    assert payload["classification"]["family"] == "utility"
    assert payload["classification"]["category"] == "diagnostics"


def test_inspect_missing_iso_exits_error(repo_root: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    code, _, err = run(["--repo", str(repo_root), "--root", str(tmp_path / "state"), "provision", "inspect", "--iso", str(tmp_path / "no.iso")], capsys)
    assert code == EXIT_ERROR
    assert "not found" in err


def test_add_media_dry_run_leaves_no_manifest(repo_root: Path, debian_iso: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    root = tmp_path / "state"
    code, out, _ = run(
        ["--repo", str(repo_root), "--root", str(root), "provision", "add-media", "--iso", str(debian_iso), "--target", "both", "--dry-run"],
        capsys,
    )
    assert code == EXIT_OK
    assert "dry run" in out
    assert not (root / "manifests" / "media.json").exists()


def test_add_media_then_list_media(repo_root: Path, debian_iso: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    root = tmp_path / "state"
    code, _, _ = run(["--repo", str(repo_root), "--root", str(root), "provision", "add-media", "--iso", str(debian_iso), "--target", "usb"], capsys)
    assert code == EXIT_OK
    code, out, _ = run(["--repo", str(repo_root), "--root", str(root), "provision", "list-media"], capsys)
    assert code == EXIT_OK
    assert "debian-13.3.0-amd64" in out
    assert "usb" in out


def test_add_media_refuses_eltorito_only(repo_root: Path, windows_iso: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    code, _, err = run(
        ["--repo", str(repo_root), "--root", str(tmp_path / "state"), "provision", "add-media", "--iso", str(windows_iso), "--target", "usb"], capsys
    )
    assert code == EXIT_INVALID
    assert "no implemented boot adapter" in err


def test_add_media_refuses_live_media_for_pxe_without_root(repo_root: Path, kali_iso: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    code, _, err = run(
        ["--repo", str(repo_root), "--root", str(tmp_path / "state"), "provision", "add-media", "--iso", str(kali_iso), "--target", "pxe"], capsys
    )
    assert code == EXIT_INVALID
    assert "--with-live-root" in err


def test_remove_media_requires_confirmation(repo_root: Path, debian_iso: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    root = tmp_path / "state"
    run(["--repo", str(repo_root), "--root", str(root), "provision", "add-media", "--iso", str(debian_iso), "--target", "usb"], capsys)
    code, _, err = run(["--repo", str(repo_root), "--root", str(root), "provision", "remove-media", "--media-id", "debian-13.3.0-amd64"], capsys)
    assert code == EXIT_ERROR
    assert "--yes" in err


def test_remove_media_with_confirmation(repo_root: Path, debian_iso: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    root = tmp_path / "state"
    run(["--repo", str(repo_root), "--root", str(root), "provision", "add-media", "--iso", str(debian_iso), "--target", "usb", "--target", "usb"], capsys)
    code, _, _ = run(
        ["--repo", str(repo_root), "--root", str(root), "provision", "remove-media", "--media-id", "debian-13.3.0-amd64", "--target", "usb", "--yes"],
        capsys,
    )
    assert code == EXIT_OK
    payload = json.loads((root / "manifests" / "media.json").read_text(encoding="utf-8"))
    assert payload["records"] == []


def test_validate_reports_success(repo_root: Path, debian_iso: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    root = tmp_path / "state"
    run(["--repo", str(repo_root), "--root", str(root), "provision", "add-media", "--iso", str(debian_iso), "--target", "both"], capsys)
    code, out, _ = run(["--repo", str(repo_root), "--root", str(root), "provision", "validate"], capsys)
    assert code == EXIT_OK
    assert "validation passed" in out


def test_build_menu_dry_run(repo_root: Path, debian_iso: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    root = tmp_path / "state"
    run(["--repo", str(repo_root), "--root", str(root), "provision", "add-media", "--iso", str(debian_iso), "--target", "both"], capsys)
    code, out, _ = run(["--repo", str(repo_root), "--root", str(root), "provision", "build-menu", "--target", "both", "--dry-run"], capsys)
    assert code == EXIT_OK
    assert "would write" in out


def test_deploy_pxe_writes_artifacts(repo_root: Path, debian_iso: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    root = tmp_path / "state"
    run(["--repo", str(repo_root), "--root", str(root), "provision", "add-media", "--iso", str(debian_iso), "--target", "both"], capsys)
    code, out, _ = run(["--repo", str(repo_root), "--root", str(root), "provision", "deploy", "--target", "pxe"], capsys)
    assert code == EXIT_OK
    assert (root / "generated" / "pxe" / "dnsmasq.conf").is_file()
    assert "not executed" in out


def test_deploy_usb_requires_destination(repo_root: Path, debian_iso: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    root = tmp_path / "state"
    run(["--repo", str(repo_root), "--root", str(root), "provision", "add-media", "--iso", str(debian_iso), "--target", "usb"], capsys)
    code, _, err = run(["--repo", str(repo_root), "--root", str(root), "provision", "deploy", "--target", "usb"], capsys)
    assert code == EXIT_INVALID
    assert "--destination" in err


def test_list_profiles(repo_root: Path, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    code, out, _ = run(["--repo", str(repo_root), "--root", str(tmp_path / "state"), "provision", "list-profiles"], capsys)
    assert code == EXIT_OK
    assert "trinitycore-bnet" in out


def test_add_profile_registers_and_restores_on_failure(tmp_path: Path, repo_root: Path, capsys) -> None:  # noqa: ANN001
    working = tmp_path / "repo"
    (working / "config").mkdir(parents=True)
    (working / "profiles" / "debian").mkdir(parents=True)
    (working / "config" / "profiles.toml").write_text(
        '[[profile]]\nid = "existing"\nfamily = "debian"\nlabel = "Existing"\npreseed = ["profiles/debian/base.cfg"]\npackages = []\n', encoding="utf-8"
    )
    (working / "profiles" / "debian" / "base.cfg").write_text("d-i time/zone string UTC\n", encoding="utf-8")
    (working / "profiles" / "debian" / "packages").mkdir(parents=True)
    (working / "profiles" / "debian" / "packages" / "base.txt").write_text("sudo\n", encoding="utf-8")
    for source in ("families.toml", "media-categories.toml"):
        (working / "config" / source).write_text((repo_root / "config" / source).read_text(encoding="utf-8"), encoding="utf-8")

    code, _, err = run(
        [
            "--repo",
            str(working),
            "--root",
            str(tmp_path / "state"),
            "provision",
            "add-profile",
            "--id",
            "broken",
            "--family",
            "debian",
            "--preseed",
            "profiles/debian/base.cfg",
            "--packages",
            "profiles/debian/packages/base.txt",
        ],
        capsys,
    )
    assert code == EXIT_INVALID
    assert "restored" in err
    assert "broken" not in (working / "config" / "profiles.toml").read_text(encoding="utf-8")


def _minimal_repo(tmp_path: Path, repo_root: Path) -> Path:
    """Build a small repository whose registry validates, for profile tests."""
    working = tmp_path / "repo-min"
    (working / "config").mkdir(parents=True)
    (working / "profiles" / "debian").mkdir(parents=True)
    preseed = (
        "d-i debian-installer/locale string en_US.UTF-8\n"
        "d-i mirror/http/hostname string deb.debian.org\n"
        "d-i partman/confirm boolean true\n"
        "d-i passwd/username string admiral\n"
        "d-i pkgsel/include string sudo\n"
    )
    (working / "profiles" / "debian" / "base.cfg").write_text(preseed, encoding="utf-8")
    (working / "config" / "profiles.toml").write_text(
        '[[profile]]\nid = "existing"\nfamily = "debian"\nlabel = "Existing"\npreseed = ["profiles/debian/base.cfg"]\npackages = []\n',
        encoding="utf-8",
    )
    for source in ("families.toml", "media-categories.toml"):
        (working / "config" / source).write_text((repo_root / "config" / source).read_text(encoding="utf-8"), encoding="utf-8")
    return working


def test_add_profile_imports_an_external_preseed(tmp_path: Path, repo_root: Path, capsys) -> None:  # noqa: ANN001
    """Point the tool at a preseed anywhere on disk and it registers the profile."""
    working = _minimal_repo(tmp_path, repo_root)
    foreign = tmp_path / "elsewhere" / "custom.cfg"
    foreign.parent.mkdir()
    foreign.write_text(
        "d-i debian-installer/locale string en_US.UTF-8\n"
        "d-i mirror/http/hostname string deb.debian.org\n"
        "d-i partman/confirm boolean true\n"
        "d-i passwd/username string admiral\n"
        "d-i pkgsel/include string sudo curl\n",
        encoding="utf-8",
    )
    code, out, err = run(
        [
            "--repo",
            str(working),
            "--root",
            str(tmp_path / "state"),
            "provision",
            "add-profile",
            "--id",
            "imported",
            "--family",
            "debian",
            "--label",
            "Imported",
            "--copy-from",
            str(foreign),
            "--no-build",
        ],
        capsys,
    )
    assert code == EXIT_OK, err
    assert "registered profile imported" in out
    copied = working / "profiles" / "debian" / "imported.cfg"
    assert copied.is_file()
    assert copied.read_text(encoding="utf-8") == foreign.read_text(encoding="utf-8")
    assert 'id = "imported"' in (working / "config" / "profiles.toml").read_text(encoding="utf-8")


def test_add_profile_dry_run_copies_nothing(tmp_path: Path, repo_root: Path, capsys) -> None:  # noqa: ANN001
    """A dry run reports the plan and leaves the checkout untouched."""
    working = _minimal_repo(tmp_path, repo_root)
    foreign = tmp_path / "elsewhere" / "custom.cfg"
    foreign.parent.mkdir()
    foreign.write_text("d-i time/zone string UTC\n", encoding="utf-8")
    before = (working / "config" / "profiles.toml").read_text(encoding="utf-8")
    code, out, _ = run(
        [
            "--repo",
            str(working),
            "--root",
            str(tmp_path / "state"),
            "provision",
            "add-profile",
            "--id",
            "planned",
            "--family",
            "debian",
            "--copy-from",
            str(foreign),
            "--dry-run",
        ],
        capsys,
    )
    assert code == EXIT_OK
    assert "would append profile block" in out
    assert "would rebuild the pxe menus" in out
    assert not (working / "profiles" / "debian" / "planned.cfg").exists()
    assert (working / "config" / "profiles.toml").read_text(encoding="utf-8") == before


def test_add_profile_publishes_the_new_profile(tmp_path: Path, repo_root: Path, debian_iso: Path, capsys) -> None:  # noqa: ANN001
    """Registering must refresh the artifacts, not reuse the pre-edit registry."""
    working = _minimal_repo(tmp_path, repo_root)
    root = tmp_path / "state"
    run(["--repo", str(working), "--root", str(root), "provision", "add-media", "--iso", str(debian_iso), "--target", "pxe"], capsys)
    foreign = tmp_path / "elsewhere" / "custom.cfg"
    foreign.parent.mkdir()
    foreign.write_text(
        "d-i debian-installer/locale string en_US.UTF-8\n"
        "d-i mirror/http/hostname string deb.debian.org\n"
        "d-i partman/confirm boolean true\n"
        "d-i passwd/username string admiral\n"
        "d-i pkgsel/include string sudo curl\n",
        encoding="utf-8",
    )
    code, out, err = run(
        [
            "--repo",
            str(working),
            "--root",
            str(root),
            "provision",
            "add-profile",
            "--id",
            "published",
            "--family",
            "debian",
            "--label",
            "Published",
            "--copy-from",
            str(foreign),
        ],
        capsys,
    )
    assert code == EXIT_OK, err
    assert "registered profile published" in out
    # The build runs against the reloaded registry: the menu artifacts are rewritten.
    assert "wrote" in out
    assert 'id = "published"' in (working / "config" / "profiles.toml").read_text(encoding="utf-8")
    # Synthetic fixtures classify without unattended support, so no preseed is
    # emitted here; production media do and the preseed appears next to the menus.
