"""Package manifest parsing, merging and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from provisioning.errors import ValidationError
from provisioning.packages.manifest import PKGSEL_PLACEHOLDER, load_package_files, parse_package_lines
from provisioning.packages.validate import manifest_summary, validate_package_files


def test_parse_ignores_comments_and_blanks() -> None:
    text = "# comment\nsudo\n\n  curl  # trailing\ngit\n"
    assert parse_package_lines(text) == ["sudo", "curl", "git"]


def test_merge_deduplicates_deterministically(tmp_path: Path) -> None:
    first = tmp_path / "a.txt"
    second = tmp_path / "b.txt"
    first.write_text("sudo\ncurl\n", encoding="utf-8")
    second.write_text("curl\ngit\n", encoding="utf-8")
    manifest = load_package_files([first, second])
    assert manifest.packages == ["sudo", "curl", "git"]
    assert manifest.duplicates == ["curl"]
    assert manifest.render_pkgsel() == "sudo curl git"


def test_repository_base_lists_are_valid(repo_root: Path) -> None:
    paths = [repo_root / "profiles" / "debian" / "packages" / name for name in ("base.txt", "server.txt", "workstation.txt", "collective.txt")]
    manifest = load_package_files(paths)
    assert "openssh-server" in manifest.packages
    assert manifest.duplicates == []


def test_invalid_package_name_is_rejected(tmp_path: Path) -> None:
    bad = tmp_path / "bad.txt"
    bad.write_text("Sudo apt-get install rm -rf\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="invalid package name"):
        load_package_files([bad])


def test_missing_file_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="package list not found"):
        load_package_files([tmp_path / "nope.txt"])


def test_placeholder_is_declared() -> None:
    assert PKGSEL_PLACEHOLDER == "injected-by-package-manifest"


def test_validate_reports_missing_repository_packages(tmp_path: Path) -> None:
    packages = tmp_path / "p.txt"
    packages.write_text("sudo\nghost-package\n", encoding="utf-8")
    index = tmp_path / "available.txt"
    index.write_text("sudo\n", encoding="utf-8")
    problems = validate_package_files([packages], available=index)
    assert any("ghost-package" in problem for problem in problems)


def test_summary_reports_duplicates(tmp_path: Path) -> None:
    first = tmp_path / "a.txt"
    second = tmp_path / "b.txt"
    first.write_text("sudo\n", encoding="utf-8")
    second.write_text("sudo\n", encoding="utf-8")
    summary = manifest_summary(load_package_files([first, second]))
    assert "1 duplicate(s) collapsed" in summary
