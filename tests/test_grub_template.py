"""The committed USB GRUB template must be bootable as shipped."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = REPO_ROOT / "grub" / "grub.cfg"
THEME_REF = re.compile(r"themes/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")


def test_template_has_no_unresolved_placeholders() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    assert "{{" not in text
    assert "YOUR_UUID" not in text


def test_template_resolves_the_media_by_label() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    assert "insmod search_label" in text
    assert "search --no-floppy --label MULTIBOOT --set=root" in text
    assert "--fs-uuid" not in text


def test_every_referenced_theme_asset_exists() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    references = {f"grub/themes/{theme}/{asset}" for theme, asset in THEME_REF.findall(text)}
    assert references
    missing = sorted(path for path in references if not (REPO_ROOT / path).is_file())
    assert missing == []


def test_graphics_output_guarded_by_module_load() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    guard = text.index("if insmod gfxterm; then")
    terminal = text.index("terminal_output gfxterm")
    assert guard < terminal


def test_power_entries_are_present() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    assert 'menuentry "Reboot Computer"' in text
    assert 'menuentry "Shutdown Computer"' in text
    active = [line for line in text.splitlines() if line.startswith("menuentry ")]
    assert len(active) == 2


@pytest.mark.skipif(shutil.which("grub-script-check") is None, reason="grub-script-check not installed")
def test_template_parses_with_grub_script_check() -> None:
    completed = subprocess.run(["grub-script-check", str(TEMPLATE)], capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stderr
