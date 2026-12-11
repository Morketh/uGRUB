"""GRUB menu model and renderers."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from helpers import ingest
from provisioning.errors import ValidationError
from provisioning.grub.generate import GrubOptions, render_network_config, render_removable_config, validate_rendered
from provisioning.grub.model import AUTO_LABEL, NORMAL_LABEL, UNATTENDED_LABEL, build_menu_model
from provisioning.media.detect import ClassificationRules
from provisioning.media.manifest import MediaManifest
from provisioning.profiles.load import ProfileRegistry
from provisioning.workspace import Workspace


def usb_model(record, registry: ProfileRegistry, rules: ClassificationRules):  # noqa: ANN001, ANN201
    manifest = MediaManifest()
    manifest.add(record)
    return build_menu_model(list(manifest.records.values()), registry, rules, "usb")


def pxe_model(record, registry: ProfileRegistry, rules: ClassificationRules):  # noqa: ANN001, ANN201
    manifest = MediaManifest()
    manifest.add(record)
    return build_menu_model(list(manifest.records.values()), registry, rules, "pxe")


def test_usb_bios_render(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    rendered = render_removable_config(usb_model(record, registry, rules), GrubOptions(uuid="ABCD-1234"), "bios")
    assert rendered.problems == []
    assert "search --no-floppy --fs-uuid --set=root ABCD-1234" in rendered.text
    assert "linux (loop)/install.amd/vmlinuz" in rendered.combined_text()
    assert "http," not in rendered.combined_text()
    assert 'if [ "$grub_platform" = "efi" ]; then' in rendered.combined_text()
    assert "insmod vbe" in rendered.combined_text()


def test_usb_uefi_render_uses_label_without_uuid(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    rendered = render_removable_config(usb_model(record, registry, rules), GrubOptions(), "uefi")
    assert "search --no-floppy --label --set=root MULTIBOOT" in rendered.text
    assert "insmod efi_gop" in rendered.text


def test_usb_theme_references_are_preserved(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    text = render_removable_config(usb_model(record, registry, rules), GrubOptions(theme="Tela"), "uefi").text
    assert "set theme=($root)/boot/grub/themes/Tela/theme.txt" in text
    assert "loadfont ($root)/boot/grub/themes/Tela/dejavu_32.pf2" in text


def test_pxe_render_has_http_and_no_uuid(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    rendered = render_network_config(pxe_model(record, registry, rules), GrubOptions(http_base="192.168.2.104:8080"), "uefi")
    assert rendered.problems == []
    assert "insmod http" in rendered.text
    assert "linux (http,192.168.2.104:8080)/media/pxe/production/debian/debian-13.3.0-amd64/payload/vmlinuz" in rendered.combined_text()
    assert "--fs-uuid" not in rendered.combined_text()
    assert "--label" not in rendered.combined_text()


def test_pxe_preseed_url_is_a_real_url(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    text = render_network_config(pxe_model(record, registry, rules), GrubOptions(http_base="192.168.2.104"), "bios").combined_text()
    assert "preseed/url=http://192.168.2.104/preseed/trinitycore-bnet.cfg" in text
    assert "(http," not in text.split("preseed/url=")[1].split("\n")[0]


def test_categories_and_families_nest(workspace: Workspace, debian_iso: Path, kali_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    manifest = MediaManifest()
    manifest.add(ingest(workspace, debian_iso, rules, registry, ("usb",)))
    manifest.add(ingest(workspace, kali_iso, rules, registry, ("usb",)))
    model = build_menu_model(list(manifest.records.values()), registry, rules, "usb")
    assert [category.category for category in model.categories] == ["production", "security"]
    assert model.categories[1].label == "Security"
    assert model.categories[0].families[0].label == "Debian"


def test_unattended_entries_come_from_the_registry(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    model = pxe_model(record, registry, rules)
    entries = [entry for family in model.categories[0].families for distro in family.distros for entry in distro.entries]
    unattended = [entry for entry in entries if entry.kind == "unattended"]
    assert {entry.profile_id for entry in unattended} == set(registry.ids())
    assert {entry.label for entry in unattended} == {registry.get(profile_id).label for profile_id in registry.ids()}
    text = render_network_config(model, GrubOptions(), "uefi").combined_text()
    assert UNATTENDED_LABEL in text


def test_media_not_staged_for_target_is_suppressed(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    model = build_menu_model([record], registry, rules, "pxe")
    assert model.entry_count == 0
    assert model.suppressed[0][1] == "not staged for pxe"


def test_unsupported_handler_is_suppressed_with_reason(workspace: Workspace, windows_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, windows_iso, rules, registry, ("usb",))
    model = build_menu_model([record], registry, rules, "usb")
    assert model.entry_count == 0
    assert "no menu-capable boot payload" in model.suppressed[0][1]


def test_missing_payload_is_rejected_by_renderer(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    record.targets["pxe"].path = ""
    with pytest.raises(ValidationError, match="no staged path"):
        render_network_config(pxe_model(record, registry, rules), GrubOptions(), "uefi")


def test_wrong_target_model_is_rejected(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    with pytest.raises(ValueError, match="requires a pxe model"):
        render_network_config(usb_model(record, registry, rules), GrubOptions(), "uefi")
    with pytest.raises(ValueError, match="requires a usb model"):
        render_removable_config(pxe_model(record, registry, rules), GrubOptions(), "uefi")


def test_unknown_firmware_is_rejected(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    with pytest.raises(ValueError, match="unknown firmware"):
        render_removable_config(usb_model(record, registry, rules), GrubOptions(), "coreboot")


def test_rendered_output_has_provenance_header(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    record = ingest(workspace, debian_iso, rules, registry, ("usb", "pxe"))
    assert render_network_config(pxe_model(record, registry, rules), GrubOptions(), "bios").text.startswith("# Generated by ugrpc")
    assert render_removable_config(usb_model(record, registry, rules), GrubOptions(), "bios").text.startswith("# Generated by ugrpc")


def test_validate_rendered_rejects_wrong_target_tokens() -> None:
    from provisioning.grub.generate import RenderedMenu

    bad_usb = RenderedMenu(text="# header\nlinux (http,1.2.3.4)/x\n", target="usb", firmware="uefi")
    assert any("network HTTP device" in problem for problem in validate_rendered(bad_usb))
    bad_pxe = RenderedMenu(text="# header\nsearch --no-floppy --fs-uuid --set=root ABCD\n", target="pxe", firmware="uefi")
    assert any("USB UUID reference" in problem for problem in validate_rendered(bad_pxe))


def levels(rendered) -> dict[str, str]:  # noqa: ANN001
    """Return every rendered menu level keyed by its file path."""
    return {"grub.cfg": rendered.text, **rendered.files}


def test_unattended_installers_render_as_one_submenu(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """Installer profiles collapse into a single submenu with short child labels."""
    rendered = render_network_config(pxe_model(ingest(workspace, debian_iso, rules, registry, ("pxe",)), registry, rules), GrubOptions(), "uefi")
    files = levels(rendered)
    distro = next(path for path in files if path.startswith("menu/production-debian-debian-13-3-0") and path.endswith(".cfg") and "unattended" not in path)
    assert 'submenu "Unattended Collective Installer"' in files[distro]
    assert 'menuentry "Unattended' not in rendered.combined_text()

    group = next(path for path in files if path.endswith("-unattended-collective-installer.cfg"))
    labels = [label for label in re.findall(r'^menuentry "([^"]+)"', files[group], re.MULTILINE) if label not in {"Back", "Main Menu"}]
    assert set(labels) == {"Server", "TrinityCore BNet"}


def test_installer_submenu_entries_keep_their_boot_commands(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """Grouping must not alter kernel, initrd or preseed arguments."""
    rendered = render_network_config(pxe_model(ingest(workspace, debian_iso, rules, registry, ("pxe",)), registry, rules), GrubOptions(), "uefi")
    files = levels(rendered)
    distro = next(path for path in files if path.startswith("menu/production-debian-debian-13-3-0") and "unattended" not in path)
    group = next(path for path in files if path.endswith("-unattended-collective-installer.cfg"))

    def boot_lines(text: str) -> list[tuple[str, str]]:
        linux = [line.strip() for line in text.splitlines() if line.strip().startswith("linux ")]
        initrd = [line.strip() for line in text.splitlines() if line.strip().startswith("initrd ")]
        return list(zip(linux, initrd, strict=True))

    normal = boot_lines(files[distro])
    installers = boot_lines(files[group])
    assert len(normal) == 1
    assert len(installers) == 2
    payload = normal[0][0].split(" priority=critical")[0]
    for linux, initrd_line in installers:
        assert linux.split(" auto=true")[0] == payload
        assert initrd_line == normal[0][1]
    assert "/preseed/trinitycore-bnet.cfg" in files[group]
    assert "/preseed/server.cfg" in files[group]


def test_every_nested_level_carries_back_and_main_menu(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """Each level below the top navigates to its parent and to the main menu."""
    from provisioning.grub.generate import build_menu_tree

    record = ingest(workspace, debian_iso, rules, registry, ("pxe",))
    model = pxe_model(record, registry, rules)
    rendered = render_network_config(model, GrubOptions(), "uefi")
    files = levels(rendered)
    root_name = "grub.cfg"

    for node in _walk_nodes(build_menu_tree(model)):
        if not node.key:
            assert "menuentry \"Back\"" not in files[root_name]
            assert "menuentry \"Main Menu\"" not in files[root_name]
            continue
        path = f"menu/{node.key}.cfg"
        text = files[path]
        assert 'menuentry "Main Menu"' in text
        assert "configfile " in text
        main_target = next(line for line in text.splitlines() if line.strip().startswith("configfile") and line.rstrip().endswith(root_name))
        assert main_target
        if node.parent:
            back = [line for line in text.splitlines() if line.strip().startswith("configfile") and line.rstrip().endswith(f"menu/{node.parent}.cfg")]
            assert back, f"{path} has no Back entry to its parent {node.parent}"
        else:
            assert 'menuentry "Back"' not in text


def test_navigation_targets_resolve_to_rendered_levels(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """Every configfile target in every level must name an existing level file."""
    rendered = render_network_config(pxe_model(ingest(workspace, debian_iso, rules, registry, ("pxe",)), registry, rules), GrubOptions(), "uefi")
    files = levels(rendered)
    known = {path.rsplit("/", 1)[-1] for path in files}
    for path, text in files.items():
        for target in re.findall(r"^\s*configfile (\S+)$", text, re.MULTILINE):
            assert target.rsplit("/", 1)[-1] in known, f"{path}: dangling configfile target {target}"


def test_no_level_repeats_a_menu_label(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """Duplicate entries inside one level would make navigation ambiguous."""
    rendered = render_network_config(pxe_model(ingest(workspace, debian_iso, rules, registry, ("pxe",)), registry, rules), GrubOptions(), "uefi")
    for path, text in levels(rendered).items():
        labels = re.findall(r'^menuentry "([^"]+)"', text, re.MULTILINE)
        assert len(labels) == len(set(labels)), f"{path}: {labels}"


def test_usb_levels_navigate_through_the_filesystem(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """Removable media navigates with ($root) paths, never with an HTTP device."""
    rendered = render_removable_config(usb_model(ingest(workspace, debian_iso, rules, registry, ("usb",)), registry, rules), GrubOptions(uuid="ABCD-1234"), "uefi")
    for text in levels(rendered).values():
        assert "(http," not in text
        for target in re.findall(r"^\s*configfile (\S+)$", text, re.MULTILINE):
            assert target.startswith("($root)/boot/grub/")


def _walk_nodes(node):  # noqa: ANN001, ANN202
    """Yield a menu node and its descendants."""
    yield node
    for child in node.children:
        yield from _walk_nodes(child)


def test_nested_levels_never_boot_on_their_own_by_default(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """An interactive server must not walk itself into an install.

    Every level other than the top carries `set timeout=-1`, so a machine left at
    a submenu waits instead of booting the first entry.
    """
    rendered = render_network_config(pxe_model(ingest(workspace, debian_iso, rules, registry, ("pxe",)), registry, rules), GrubOptions(), "uefi")
    for path, text in levels(rendered).items():
        if path == "grub.cfg":
            continue
        assert "set timeout=-1" in text, path
        assert "set default=0" not in text, path


def test_auto_boot_times_out_every_level_on_its_first_entry(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """With auto_boot on, a serial-only or headless machine reaches a profile.

    GRUB cannot be driven when the console is redirected to serial, so the chain
    has to select for itself: every level takes entry 0 after the timeout.
    """
    rendered = render_network_config(
        pxe_model(ingest(workspace, debian_iso, rules, registry, ("pxe",)), registry, rules),
        GrubOptions(auto_boot=True, timeout=7, boot_path=("Production", "Debian", "Debian 13.3.0")),
        "uefi",
    )
    files = levels(rendered)
    assert 'set default="Production"' in files["grub.cfg"]
    nested = {path: text for path, text in files.items() if path != "grub.cfg"}
    assert nested
    for path, text in nested.items():
        assert "set timeout=7" in text, path
        assert "timeout=-1" not in text, path
    assert 'set default="Debian"' in files["menu/production.cfg"]
    assert 'set default="Debian 13.3.0"' in files["menu/production-debian.cfg"]


@pytest.mark.skipif(shutil.which("grub-script-check") is None, reason="grub-script-check not installed")
def test_generated_levels_parse_with_grub_script_check(
    workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry, tmp_path: Path
) -> None:
    """Every generated level, not just the top-level menu, must be valid GRUB script."""
    record = ingest(workspace, debian_iso, rules, registry, ("pxe", "usb"))
    rendered_pxe = render_network_config(pxe_model(record, registry, rules), GrubOptions(), "uefi")
    rendered_usb = render_removable_config(usb_model(record, registry, rules), GrubOptions(uuid="ABCD-1234"), "bios")
    for rendered in (rendered_pxe, rendered_usb):
        for path, text in levels(rendered).items():
            target = tmp_path / f"{rendered.target}-{rendered.firmware}-{path.replace('/', '-')}"
            target.write_text(text, encoding="utf-8")
            completed = subprocess.run(["grub-script-check", str(target)], capture_output=True, text=True, check=False)
            assert completed.returncode == 0, f"{path}: {completed.stderr}"


def test_usb_config_boots_both_firmwares_from_one_file(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """One installed grub.cfg must select its modules from grub_platform."""
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    bios = render_removable_config(usb_model(record, registry, rules), GrubOptions(uuid="ABCD-1234"), "bios")
    uefi = render_removable_config(usb_model(record, registry, rules), GrubOptions(uuid="ABCD-1234"), "uefi")
    for rendered in (bios, uefi):
        text = rendered.combined_text()
        assert 'if [ "$grub_platform" = "efi" ]; then' in text
        assert "insmod efi_gop" in text
        assert "insmod vbe" in text
    assert _entry_bodies(bios.combined_text()) == _entry_bodies(uefi.combined_text())


def _entry_bodies(text: str) -> list[str]:
    """Return every boot command, ignoring provenance headers."""
    return [line.strip() for line in text.splitlines() if line.strip().startswith(("linux ", "initrd ", "kfreebsd ", "configfile "))]


def test_installer_entries_forward_logs_when_a_collector_is_configured(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """A configured collector adds the d-i remote syslog parameters to PXE entries."""
    record = ingest(workspace, debian_iso, rules, registry, ("pxe",))
    rendered = render_network_config(pxe_model(record, registry, rules), GrubOptions(log_host="192.168.2.210"), "uefi")
    text = rendered.combined_text()
    assert "log_host=192.168.2.210" in text
    assert "log_port=514" in text
    assert "BOOT_DEBUG" not in text
    assert "preseed/url=" in text


def test_installer_entries_do_not_log_without_a_collector(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """No collector configured means no extra kernel arguments."""
    record = ingest(workspace, debian_iso, rules, registry, ("pxe",))
    rendered = render_network_config(pxe_model(record, registry, rules), GrubOptions(), "uefi")
    assert "log_host=" not in rendered.combined_text()


def test_removable_media_never_forwards_installer_logs(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """Remote logging is a PXE debugging aid; USB installs must not carry it."""
    record = ingest(workspace, debian_iso, rules, registry, ("usb",))
    rendered = render_removable_config(usb_model(record, registry, rules), GrubOptions(log_host="192.168.2.210"), "uefi")
    assert "log_host=" not in rendered.combined_text()


def test_installer_entries_mirror_to_serial_when_enabled(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """A serial console is added only when it is configured."""
    record = ingest(workspace, debian_iso, rules, registry, ("pxe",))
    enabled = render_network_config(pxe_model(record, registry, rules), GrubOptions(serial_console=True), "uefi")
    assert "console=ttyS0,115200n8" in enabled.combined_text()
    assert "console=tty0" in enabled.combined_text()

    disabled = render_network_config(pxe_model(record, registry, rules), GrubOptions(), "uefi")
    assert "console=ttyS0" not in disabled.combined_text()


def test_serial_mirror_names_the_serial_console_first(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """With a serial console present, ttyS0 is named before tty0.

    Measured on a real installer: once ttyS0 appears on the command line, d-i writes its
    dialogs there whatever the order, and the graphical console freezes on the last
    kernel line. Serial is therefore a debugging setting; this test only pins the order
    the renderer emits so the output stays stable and reviewable.
    """
    record = ingest(workspace, debian_iso, rules, registry, ("pxe",))
    rendered = render_network_config(pxe_model(record, registry, rules), GrubOptions(serial_console=True), "uefi")
    text = rendered.combined_text()
    serial = text.find("console=ttyS0,115200n8")
    graphical = text.find("console=tty0")
    assert serial != -1 and graphical != -1
    assert serial < graphical, "ttyS0 is named before tty0"


def test_serial_only_console_drops_tty0(workspace: Workspace, debian_iso: Path, rules: ClassificationRules, registry: ProfileRegistry) -> None:
    """A serial-only console must not leave a second prompt nobody can reach.

    d-i reads keystrokes from one console and mirrors its screen to the others, so
    offering tty0 and ttyS0 together produces a prompt drawn where it cannot be
    answered. serial_only removes tty0 from the kernel command line entirely.
    """
    record = ingest(workspace, debian_iso, rules, registry, ("pxe",))
    only = render_network_config(pxe_model(record, registry, rules), GrubOptions(serial_console=True, serial_only=True), "uefi")
    text = only.combined_text()
    assert "console=ttyS0,115200n8" in text
    assert "console=tty0" not in text


def pxe_entry(model, media_id: str):  # noqa: ANN001, ANN201
    for category in model.categories:
        for family in category.families:
            for distro in family.distros:
                for entry in distro.entries:
                    if entry.media_id == media_id:
                        return entry
    raise AssertionError(f"no menu entry for {media_id}")


def test_prepared_proxmox_entry_carries_the_automation_token(
    workspace: Workspace, proxmox_auto_iso: Path, rules: ClassificationRules, registry: ProfileRegistry
) -> None:
    record = ingest(workspace, proxmox_auto_iso, rules, registry, ("pxe",))
    entry = pxe_entry(pxe_model(record, registry, rules), record.media_id)
    assert "proxmox-start-auto-installer" in entry.args
    assert entry.label == AUTO_LABEL


def test_plain_proxmox_entry_stays_interactive(
    workspace: Workspace, proxmox_iso: Path, rules: ClassificationRules, registry: ProfileRegistry
) -> None:
    record = ingest(workspace, proxmox_iso, rules, registry, ("pxe",))
    entry = pxe_entry(pxe_model(record, registry, rules), record.media_id)
    # The token without a mode file drops the installer to a debug shell.
    assert "proxmox-start-auto-installer" not in entry.args
    assert entry.label == NORMAL_LABEL
