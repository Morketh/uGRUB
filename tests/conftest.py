"""Shared fixtures.

Media fixtures are real ISO9660 images built on disk with pycdlib: tests exercise
the same code path as production inspection instead of mocking the filesystem.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pycdlib
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))


@pytest.fixture(autouse=True)
def fixed_host_address(monkeypatch: pytest.MonkeyPatch) -> str:
    """Pin the address a deployment resolves from this machine.

    Menu URLs are derived from the host's own interface now, so the lookup is
    replaced with a constant: tests assert exact URLs instead of depending on
    whatever address the machine running them happens to have.
    """
    monkeypatch.setattr("provisioning.api.application.host_ipv4", lambda interface="": "192.168.2.104")
    return "192.168.2.104"


@pytest.fixture(scope="session", autouse=True)
def preseed_secrets(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Provide out-of-band preseed secrets for the whole session.

    Profiles reference credentials with ``{{secret:name}}`` tokens; the repository
    never carries values. Tests write throwaway hashes to a temporary file so the
    real secrets file on a workstation is never required or touched.
    """
    path = tmp_path_factory.mktemp("secrets") / "secrets.toml"
    path.write_text(
        "[secrets]\n"
        'admiral_password_hash = "$6$testsalt$testhashadmiral"\n'
        "\n[users]\n"
        'zaine = "$6$testsalt$testhashzaine"\n',
        encoding="utf-8",
    )
    os.environ["UGRUB_SECRETS"] = str(path)
    return path

from provisioning.media.detect import ClassificationRules  # noqa: E402
from provisioning.profiles.load import ProfileRegistry  # noqa: E402
from provisioning.workspace import Workspace  # noqa: E402


def build_iso(path: Path, volume_id: str, files: dict[str, bytes]) -> Path:
    """Create a real ISO9660 image with the given volume id and files.

    Joliet names are used so the on-disk tree keeps the original case; the
    control plane prefers Rock Ridge, then Joliet, which matches how real
    distribution images are authored.

    Args:
        path: Destination image path.
        volume_id: ISO9660 volume identifier.
        files: Mapping of POSIX path to file content.

    Returns:
        The image path.
    """
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, rock_ridge="1.09", vol_ident=volume_id[:32])
    directories: dict[str, str] = {"/": ""}
    for index, (name, content) in enumerate(sorted(files.items())):
        parts = name.strip("/").split("/")
        accumulated = ""
        parent_iso = ""
        for depth, part in enumerate(parts[:-1]):
            accumulated += "/" + part
            if accumulated not in directories:
                iso_dir = f"{parent_iso}/D{index:03d}{depth:02d}"
                iso.add_directory(iso_path=iso_dir, rr_name=part)
                directories[accumulated] = iso_dir
            parent_iso = directories[accumulated]
        buffer = io.BytesIO(content)
        iso.add_fp(buffer, len(content), iso_path=f"{parent_iso}/F{index:03d}.BIN", rr_name=parts[-1])
    iso.write(str(path))
    iso.close()
    return path


@pytest.fixture(scope="session")
def media_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Directory holding every generated ISO fixture."""
    return tmp_path_factory.mktemp("media")


@pytest.fixture(scope="session")
def debian_iso(media_dir: Path) -> Path:
    """Debian netinst layout with a Debian volume identifier."""
    return build_iso(
        media_dir / "debian-13.3.0-amd64-netinst.iso",
        "Debian 13.3.0 amd64 n",
        {
            "install.amd/vmlinuz": b"kernel",
            "install.amd/initrd.gz": b"initrd",
            ".disk/info": b'Debian GNU/Linux 13.3.0 "Trixie" - Official amd64 NETINST\n',
            "efi/boot/bootx64.efi": b"efi",
            "isolinux/isolinux.bin": b"bios",
            "boot/grub/grub.cfg": b"set timeout=0\n",
        },
    )


@pytest.fixture(scope="session")
def kali_iso(media_dir: Path) -> Path:
    """Kali live layout."""
    return build_iso(
        media_dir / "kali-linux-2025.2-live-everything-amd64.iso",
        "Kali Live",
        {
            "live/vmlinuz": b"kernel",
            "live/initrd.img": b"initrd",
            "live/filesystem.squashfs": b"squashfs",
            "efi/boot/bootx64.efi": b"efi",
        },
    )


@pytest.fixture(scope="session")
def ubuntu_iso(media_dir: Path) -> Path:
    """Ubuntu casper layout, detected through the volume identifier."""
    return build_iso(
        media_dir / "ubuntu-24.04-desktop-amd64.iso",
        "Ubuntu 24.04 LTS amd64",
        {
            "casper/vmlinuz": b"kernel",
            "casper/initrd": b"initrd",
            "efi/boot/bootx64.efi": b"efi",
            "isolinux/isolinux.bin": b"bios",
        },
    )


CASPER_FILES = {
    "casper/vmlinuz": b"kernel",
    "casper/initrd": b"initrd",
    "efi/boot/bootx64.efi": b"efi",
    "isolinux/isolinux.bin": b"bios",
}


@pytest.fixture(scope="session")
def ubuntu_desktop_iso(media_dir: Path) -> Path:
    """Ubuntu Desktop 24.04.4: edition evidence in the file name."""
    return build_iso(media_dir / "ubuntu-24.04.4-desktop-amd64.iso", "Ubuntu 24.04.4 LTS amd64", dict(CASPER_FILES))


@pytest.fixture(scope="session")
def ubuntu_server_iso(media_dir: Path) -> Path:
    """Ubuntu Server 24.04.4: edition evidence in the volume identifier."""
    return build_iso(media_dir / "ubuntu-24.04.4-live-server-amd64.iso", "Ubuntu-Server 24.04.4 LTS amd64", dict(CASPER_FILES))


@pytest.fixture(scope="session")
def ubuntu_24043_iso(media_dir: Path) -> Path:
    """Ubuntu 24.04.3 media published without edition evidence in its name."""
    return build_iso(media_dir / "ubuntu-24.04.3-amd64.iso", "Ubuntu 24.04.3 LTS amd64", dict(CASPER_FILES))


@pytest.fixture(scope="session")
def ubuntu_2510_iso(media_dir: Path) -> Path:
    """Ubuntu 25.10 media published without edition evidence in its name."""
    return build_iso(media_dir / "ubuntu-25.10-amd64.iso", "Ubuntu 25.10 amd64", dict(CASPER_FILES))


@pytest.fixture(scope="session")
def ubuntu_24043_server_iso(media_dir: Path) -> Path:
    """Ubuntu 24.04.3 server image, as published upstream."""
    return build_iso(media_dir / "ubuntu-24.04.3-live-server-amd64.iso", "Ubuntu-Server 24.04.3 LTS amd64", dict(CASPER_FILES))


@pytest.fixture(scope="session")
def ubuntu_24043_desktop_iso(media_dir: Path) -> Path:
    """Ubuntu 24.04.3 desktop image, as published upstream."""
    return build_iso(media_dir / "ubuntu-24.04.3-desktop-amd64.iso", "Ubuntu 24.04.3 LTS amd64", dict(CASPER_FILES))


@pytest.fixture(scope="session")
def rhel_iso(media_dir: Path) -> Path:
    """RHEL install layout."""
    return build_iso(
        media_dir / "rhel-9.5-x86_64-dvd.iso",
        "RHEL-9-5-0-BaseOS-x86_64",
        {
            "images/pxeboot/vmlinuz": b"kernel",
            "images/pxeboot/initrd.img": b"initrd",
            ".treeinfo": b"[general]\nname = Red Hat Enterprise Linux\nversion = 9.5\narch = x86_64\n",
            "efi/boot/bootx64.efi": b"efi",
        },
    )


@pytest.fixture(scope="session")
def windows_iso(media_dir: Path) -> Path:
    """Windows setup layout: no kernel in the ISO9660 tree."""
    return build_iso(
        media_dir / "Win11_24H2_English_x64.iso",
        "WINDOWS 11",
        {
            "sources/boot.wim": b"wim",
            "bootmgr": b"bootmgr",
            "efi/boot/bootx64.efi": b"efi",
        },
    )


@pytest.fixture(scope="session")
def freebsd_iso(media_dir: Path) -> Path:
    """FreeBSD install layout."""
    return build_iso(
        media_dir / "FreeBSD-14.1-RELEASE-amd64-disc1.iso",
        "FreeBSD-14.1-RELEASE-amd64",
        {
            "boot/kernel/kernel": b"kernel",
            "boot/mfsroot.gz": b"mfsroot",
            "efi/boot/bootx64.efi": b"efi",
        },
    )


def zstd_bytes(content: bytes) -> bytes:
    """Compress ``content`` with the zstd CLI, skipping when it is unavailable."""
    if shutil.which("zstd") is None:
        pytest.skip("the zstd binary is required for Proxmox initrd fixtures")
    return subprocess.run(["zstd", "-1", "-q", "-c"], input=content, capture_output=True, check=True).stdout


@pytest.fixture(scope="session")
def proxmox_iso(media_dir: Path) -> Path:
    """Proxmox VE installer layout: kernel and initrd under boot/."""
    return build_iso(
        media_dir / "proxmox-ve_9.1-1.iso",
        "PVE",
        {
            "boot/linux26": b"kernel",
            "boot/initrd.img": zstd_bytes(b"original-initramfs\n"),
            "boot/grub/grub.cfg": b"menuentry 'Install Proxmox VE' {}\n",
            "efi/boot/bootx64.efi": b"efi",
            "proxmox/packages/amd64-microcode.deb": b"deb",
            ".disk/info": b"RELEASE='9.1'\nISORELEASE='1'\nISONAME='proxmox-ve'\nPRODUCT='pve'\n",
        },
    )


@pytest.fixture(scope="session")
def proxmox_auto_iso(media_dir: Path) -> Path:
    """Proxmox VE image prepared for automated installation (mode file at the root).

    ``prepare-iso`` adds exactly this file and nothing else, which is what uGRPC keys the
    installer's automation token off.
    """
    return build_iso(
        media_dir / "proxmox-ve_9.3-1-auto.iso",
        "PVE",
        {
            "boot/linux26": b"kernel",
            "boot/initrd.img": zstd_bytes(b"original-initramfs\n"),
            "boot/grub/grub.cfg": b"menuentry 'Install Proxmox VE' {}\n",
            "efi/boot/bootx64.efi": b"efi",
            "proxmox/packages/amd64-microcode.deb": b"deb",
            ".disk/info": b"RELEASE='9.3'\nISORELEASE='1'\nISONAME='proxmox-ve'\nPRODUCT='pve'\n",
            "auto-installer-mode.toml": (
                b'mode = "http"\n\n[http]\nurl = "http://192.168.2.210/preseed/proxmox/answer.toml"\n'
            ),
        },
    )


@pytest.fixture(scope="session")
def unknown_iso(media_dir: Path) -> Path:
    """Media that matches no classification rule."""
    return build_iso(media_dir / "mystery-1.0.iso", "MYSTERY DISK", {"README.TXT": b"hello"})


@pytest.fixture(scope="session")
def rules() -> ClassificationRules:
    """Classification rules from the repository configuration."""
    return ClassificationRules.load(REPO_ROOT / "config")


@pytest.fixture(scope="session")
def registry() -> ProfileRegistry:
    """Profile registry from the repository configuration."""
    return ProfileRegistry.load(REPO_ROOT)


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    """Fresh workspace rooted in a temporary directory."""
    space = Workspace(root=tmp_path / "state")
    space.ensure()
    return space


@pytest.fixture
def repo_root() -> Path:
    """Repository root containing configuration and profiles."""
    return REPO_ROOT
