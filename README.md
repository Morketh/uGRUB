# uGRUB provisioning

Shared USB and PXE provisioning control plane for uGRUB. One Python package inspects ISO
images, classifies them, stages them, composes unattended installs and generates the GRUB
menus for both a bootable USB stick and a networked PXE server.

The menu themes under `grub/themes` come from [adi1090x/uGRUB](https://github.com/adi1090x/uGRUB)
and are used unchanged, but the hand-run `fdisk`/`grub-install` procedure from that project is
**not** how this repository works. Media, menus and sticks are produced by the `ugrpc` command;
nothing is edited by hand on the target.

```
              ProvisioningApplication  (src/provisioning/api)
                          |
        +-----------------+------------------+
        |                 |                  |
      ugrpc            ugrpc tui         import provisioning.api
      (CLI)          (Textual console)     (automation)
```

All three interfaces call the same services, so a plan printed by the CLI is the plan the
console previews and the API returns.

## Status

| Area | State |
|---|---|
| Media inspect / classify / stage | works, one manifest shared by both targets |
| USB menus, preseed composition, PXE menus | works |
| PXE staging (reference-based, no ISO copies) | works |
| USB physical write workflow | implemented and gated; not yet exercised on real hardware |
| PXE stack (proxy DHCP, TFTP, HTTP) | configuration generated; services are started by the operator |
| Host onboarding (Zabbix agent + collectors) | in use on the Proxmox cluster, see `docs/pxe_onboarding.md` |

## Layout

```
src/provisioning/             control plane: inspect, classify, stage, plan, render
config/                       declarative configuration (four TOML files)
profiles/debian/              preseed fragments and package manifests
grub/themes/                  menu themes, fonts and icons
pxe/                          compose stack: HTTP, TFTP, proxy DHCP, syslog collector
deploy/nfs/                   content-store layout, staging script, host onboarding package
docs/                         staging, onboarding, USB, console and API references
state/                        local workspace: staged media, manifests, generated menus
```

| File | Governs |
|---|---|
| `config/pxe.toml` | HTTP/TFTP endpoints, network, menu theme and timeout, USB mount root and label, ISO source repository |
| `config/families.toml` | distribution detection rules and the family/category they map to |
| `config/media-categories.toml` | top-level menu sections and their order |
| `config/profiles.toml` | unattended profiles and the preseed/package fragments they compose |

`state/` is not tracked. It holds `media/<target>/<category>/<family>/<media-id>/`,
`manifests/media.json`, `generated/<target>/<firmware>/grub.cfg`, `preseed/<profile>.cfg` and
`history/operations.jsonl`.

## Requirements

Python 3.13 or newer and `pdm`. The control plane needs only `pycdlib`, which parses ISO9660
and El Torito in-process, so inspecting, classifying and staging media needs neither root nor
any distribution tooling.

- **Console**: optional `textual` (`pdm install -G tui`).
- **USB physical workflow**: root, plus `fdisk`, `udevadm`, `blkid`, `findmnt`, `mkfs.vfat`,
  `mkfs.ext4`, and `grub-install` with both the `i386-pc` and `x86_64-efi` targets installed.
- **PXE**: `docker` and `docker compose`. The stack additionally needs bootloader binaries
  (`grubnetx64.efi`, `grub/i386-pc/core.0`) that this project deliberately does not ship or
  fabricate; the `generated/pxe/tftp-manifest.txt` a deploy writes lists them and how to
  produce them.

## Installation

```sh
git clone https://github.com/Morketh/uGRUB.git
cd uGRUB
pdm install                 # control plane, CLI and dev tools
pdm install -G tui          # add the Textual console
pdm run ugrpc --version
```

## Quick start

```sh
pdm run ugrpc provision inspect   --iso /path/to/debian-13.3.0-amd64-netinst.iso
pdm run ugrpc provision add-media --iso /path/to/debian-13.3.0-amd64-netinst.iso --target both
pdm run ugrpc provision validate
pdm run ugrpc provision deploy    --target pxe
```

`add-media` inspects, classifies, stages, checksums and registers the image, then regenerates
the menus for the targets you name. `--target usb`, `--target pxe` and `--target both` are
explicit; nothing is deployed to a target you did not ask for. Partitioning is never automatic:
`deploy --target usb --destination <mount>` writes files into a stick you prepared yourself,
and `deploy --target usb --device <node>` runs the gated hardware workflow.

## Configuration

The four TOML files under `config/` are the entire configuration surface. They are re-read on
every invocation: nothing is cached between runs and nothing is read from environment
variables, so editing a file and re-running a command is the whole workflow. A missing
`config/pxe.toml` falls back to the defaults below; a malformed file, or a known key holding
the wrong type, is an error rather than a silent fallback.

### `config/pxe.toml`

| Key | Default | Meaning |
|---|---|---|
| `[http] base` | empty (this host) | HTTP origin (`host[:port]`, no scheme) the menus and preseed URLs point at; empty resolves the address this host holds |
| `[http] port` | `80` | port that origin is published on, used only while `base` is empty |
| `[http] media_prefix` | `/media` | path staged media is served under |
| `[http] preseed_prefix` | `/preseed` | path composed preseed files are served under |
| `[http] root` | `/srv/ugrub` | container path the content store is mounted at |
| `[http] iso_root` | `/srv/iso` | container path the ISO repository is mounted at |
| `[http] themes_root` | `/srv/themes` | container path the repository themes are mounted at |
| `[tftp] server` | empty (this host) | address advertised to PXE clients as the TFTP server |
| `[tftp] bootfile` | `grubnetx64.efi` | UEFI bootfile; `shimx64.efi` with a signed `grubx64.efi` when Secure Boot is enforced |
| `[tftp] bios_bootfile` | `grub/i386-pc/core.0` | legacy BIOS NBP |
| `[network] interface` | `vmbr0` | server interface on the provisioning segment |
| `[network] network` / `netmask` | `192.168.2.0` / `255.255.255.0` | proxy-DHCP range |
| `[menu] theme` | `Stylish` | theme directory under `grub/themes` |
| `[menu] timeout` | `10` | menu timeout in seconds |
| `[menu] auto_boot` | `false` | let every menu level time out instead of waiting for a keypress |
| `[menu] boot_path` | `[]` | labels selected top-down when `auto_boot` is on |
| `[usb] mount_root` / `label` | `/mnt/ugrub` / `MULTIBOOT` | physical USB workflow defaults |
| `[sources] mount` / `http_prefix` | empty | read-only ISO repository and the HTTP path it is served on |
| `[logging] host` / `port` | empty / `514` | d-i syslog destination for installer debugging |
| `[console] serial` / `baud` | `false` / `115200` | serial console instead of the machine's own screen |

`[sources]` is the only pair with interacting values. Both empty is the normal case: the
installer fetches packages from its configured mirror and nothing in the repository is
referenced. Both set adds `fetch=http://<http.base><http_prefix>/<iso>` to live media so the
live root filesystem is pulled from the original image, and only then must the HTTP service
also mount that repository read-only. Setting one of the two has no effect: `add-media`
refuses a live image whose root would be unserved, and a plan warns for a record already
staged that way.

### `config/families.toml`

`[families.<id>]` declares the family shown in menus (`label`, `description`, `id_like`).
`[distros.<id>]` maps a distribution to a family and category and supplies the evidence used
to recognise it:

```toml
[distros.debian]
family = "debian"
category = "production"
label = "Debian"
volume = ["^debian"]                 # regexes against the ISO volume id and file name
markers = ["install.amd/vmlinuz"]    # paths that must exist inside the image
```

Detection is ordered: an explicit `--distro`/`--family`/`--category` override wins, then a
`volume` pattern match (case-insensitive, against the volume identifier plus the file name),
then `markers`; a volume match outranks a marker-only match and the number of marker hits
breaks ties. Shipped rules cover debian, ubuntu, kali, pika, rhel, rocky, almalinux, fedora,
windows, freebsd and ubcd; anything else is classified as `unknown`, which `validate` and menu
generation report rather than render. Adding a distribution is a rule block here, not a code
change.

A distribution that ships several products for one version and architecture declares them
under `[distros.<id>.editions.<edition>]`, so the media identifier can tell them apart: Ubuntu
Desktop and Server register as `ubuntu-24.04.4-desktop-amd64` and
`ubuntu-24.04.4-server-amd64` instead of colliding. Identifiers belong to records, not rules:
re-adding an already registered image (same file name, byte size and classification) reuses
its identifier, and `--overwrite` updates that record instead of creating a second one.

### `config/media-categories.toml`

One table per top-level menu section: `label` is what GRUB shows, `order` sets the sequence (a
missing `order` sorts last) and `description` is used in reports. Category ids named by distro
rules or by `--category` must exist here; an override naming an unknown category is refused.

### `config/profiles.toml`

The unattended registry. Menus never scan `profiles/` for preseed files, so a profile that is
not registered here cannot appear in any menu:

```toml
[[profile]]
id = "trinitycore-bnet"
family = "debian"
label = "TrinityCore BNet"
description = "Debian 13 LVM build for the TrinityCore BNet VM."
preseed  = ["profiles/debian/trinitycore-bnet.cfg"]
packages = []
```

`preseed` fragments are composed in the listed order and later files win on duplicate keys;
`packages` lists are merged, de-duplicated and rendered as `pkgsel/include`. Paths are relative
to the repository root, and every statement must stay on one line because d-i does not
continue a value across a backslash break. A second `late_command` is ignored, since later
fragments win per question. The composed document is validated before any menu can reference
it; `ugrpc provision add-profile` appends a block, reloads the registry and restores the file
unchanged if validation rejects the result (`--dry-run` prints the block instead).

## Commands

```
ugrpc [--repo PATH] [--root PATH] [--log-level LEVEL] [--json] provision <command> [options]
```

| Global option | Default | Meaning |
|---|---|---|
| `--repo PATH` | the checkout containing the package | root holding `config/`, `profiles/` and `grub/themes` |
| `--root PATH` | `<repo>/state` | content store: staged media, manifest, generated menus, preseed |
| `--log-level LEVEL` | `warning` | `debug`, `info`, `warning`, `error` |
| `--json` | off | machine-readable output; accepted before or after the command name where supported |

| Command | Purpose |
|---|---|
| `inspect --iso PATH [--with-live-root]` | classification, payloads and evidence; writes nothing |
| `add-media --iso PATH [--target usb\|pxe\|both] [--overwrite] [--dry-run]` | stage, checksum, register, regenerate menus |
| `remove-media --media-id ID [--yes] [--dry-run]` | remove staged media for one or both targets |
| `list-media` / `list-profiles` | the registries |
| `add-profile --id ID --family F [...]` | append to `config/profiles.toml`, rollback on invalid result |
| `validate` | manifests, profiles, preseed composition and every GRUB reference; exit 2 on problems |
| `build-menu` | write generated menus and preseed files only |
| `deploy [--target …] [--destination PATH]` | apply a validated plan to a mounted USB root or the content store |
| `deploy --target usb --device NODE [--execute --confirm TOKEN]` | the gated physical USB workflow |
| `usb-discover`, `usb-inspect --device NODE`, `usb-plan --device NODE` | read-only inventory, safety report, destructive plan |
| `tui [--workspace dashboard\|media\|profiles\|usb\|pxe\|history\|settings]` | the Textual console |

`--theme`, `--timeout`, `--uuid`, `--label`, `--http-base` and `--tftp-server` override
`config/pxe.toml` for one invocation only and never write back. `--uuid` takes precedence over
`--label` in the USB root search; both are irrelevant to the networked menu, which addresses
its server by HTTP and TFTP.

Exit codes are the same for every command:

| Code | Meaning |
|---|---|
| 0 | success, including a plan printed without execution |
| 1 | runtime failure: unreadable ISO, missing source, failed workflow step, I/O error |
| 2 | invalid request or state: validation problems, unknown override, refused device, wrong or missing token, identity change, malformed configuration |

## USB target

Writing a stick is a separate, gated operation:

```sh
pdm run ugrpc provision usb-discover                   # read-only inventory
pdm run ugrpc provision usb-inspect --device /dev/sdb  # identity + safety report
pdm run ugrpc provision usb-plan    --device /dev/sdb  # full destructive plan
sudo pdm run ugrpc provision deploy --target usb --device /dev/sdb --execute
```

Execution destroys the whole selected disk: partition table, every partition, every
filesystem. The plan prints the partitions that will be replaced first. The layout is three
partitions (300 MiB EFI, 500 MiB SHARED, remainder `MULTIBOOT` holding the media), both
`grub-install` targets and the theme deployment, all in
`src/provisioning/deployment/usb_device/`; there is no second implementation. Execution
requires a confirmation token derived from the device's model, capacity and serial, is refused
for system disks, active swap, mounted partitions, stacked devices and unstable identities,
and revalidates that identity before every destructive phase. Menu UUIDs come from `blkid`
after formatting, never from a guess. See `docs/usb-provisioning.md` for the safety gate table,
the failure report format and the manual hardware validation procedure (not yet performed).

## PXE target

`pxe/compose.yaml` runs four services with independent lifecycles: `http` (nginx serving
media, preseed, menus and the onboarding package), `tftp` (bootloader payloads), `dnsmasq`
(proxy DHCP — it injects boot options, `dhcp-range=...,proxy`, and allocates no leases) and
`syslog` (the Debian Installer's remote log on UDP 514, enabled by `[logging] host` in
`config/pxe.toml`).
`ugrpc` never starts them; it generates their configuration, and installing that configuration
is an operator action (`deploy --target pxe` prints the commands it did not run).

The HTTP server block is generated from `config/pxe.toml` into `generated/pxe/nginx.conf`, so
the prefixes in the menus and the locations nginx serves come from one place:

| Prefix | Content |
|---|---|
| `/media/` | extracted kernels, initrds and copy-mode images |
| `/preseed/` | composed unattended configuration |
| `/iso/` | the ISO repository, only when `[sources]` is set |
| `/grub/uefi/`, `/grub/bios/` | the menu levels the chainload config hands over to |
| `/grub/themes/` | themes, fonts and icons |
| `/onboarding/` | the host monitoring package |

Menus are generated from the manifest, not from directory names, as a tree: each category,
family, distribution and installer group is its own level file reached with GRUB's
`configfile`, which is what lets every nested level carry its own navigation. Unattended
entries come from `config/profiles.toml` only.

Network boot support is decided per image from evidence, not assumed: live media needs its
root filesystem (`--with-live-root`), and images whose kernel lives inside an El Torito image
(for example PikaOS) are refused rather than faked.

### Storage model

USB copies complete ISOs onto the stick. PXE does not copy them at all: the original images
stay on their repository (a read-only NFS mount in the intended deployment) and the content
store keeps only the manifest, the extracted kernel/initrd and the generated configuration. A
Debian netinst therefore costs about 35 MB instead of 790 MB. Point PXE at the repository with
`[sources]`; see `docs/pxe-staging.md` for the layout, the installer source requirements
(Debian mirror versus live-media fetch) and the limits.

## Host onboarding

`deploy/nfs/provisioning/onboarding/` installs and registers the monitoring side of a node:
the Zabbix agent (passive checks), the hardware-sensor and drive-health collectors, their
cron-driven caches, and the API registration with template linking. The package is published
by the PXE HTTP service at `/onboarding/`, so a freshly installed node needs no copy of this
repository:

```sh
curl -fsS http://192.168.2.210/onboarding/proxmox-node-onboarding.sh | sudo bash -s -- --api-token "$ZBX_TOKEN"
```

`docs/pxe_onboarding.md` covers the passive-check routing, what the package installs, every
flag, verification from both the node and the server, and the failure modes worth knowing (a
cold drive cache, an old agent against a newer template, sensors the hardware does not have).

## Safety

* No command formats, partitions or mounts a device outside the gated USB workflow, and that
  workflow never runs without its confirmation token.
* No command starts, restarts or reconfigures a service.
* No credential, password hash or SSH key is generated or served. Preseed secrets are injected
  at build time from a file outside the checkout (`docs/credentials.md`); the Zabbix API token
  is passed at run time and never stored.
* Existing media is never overwritten without `--overwrite`; removal requires `--yes` or
  `--dry-run`.

## Troubleshooting

* `ugrpc provision validate` is the single consistency check: manifest, profile registry,
  preseed composition and every GRUB reference, exit 2 with all problems listed. Run it after
  editing anything under `config/`.
* A plan warning is not a failure: it names something the control plane cannot verify from
  here — a live root that has to be fetched over HTTP, a source that moved, or an installer
  that depends on a mirror.
* A source ISO that disappeared is reported by `validate`. Re-run `add-media --overwrite` or
  fix `[sources]`; do not hand-edit the manifest.
* A USB run that stopped half way: `usb-inspect` first, unmount the mounts the workflow
  created, then re-run the plan. A fresh run rewrites the partition table and is the intended
  recovery path.
* A refused device names the gate that refused it. `--allow-non-removable` relaxes only the
  removable-media check; system-disk, swap, mounted-descendant, identity, capacity and
  stacked-device gates cannot be bypassed.
* An nginx configuration file that is bind-mounted on its own ignores a replaced file (the new
  inode stays invisible to the container): write it in place or restart the container.
* `--log-level debug` traces configuration resolution and staging. The console shows the same
  records under its history workspace.

## Themes

`grub/themes` ships Slaze, Stylish, Tela and Vimix; `previews/` holds one screenshot each, and
`[menu] theme` selects the one the generated menu uses.

## Documentation

| File | Covers |
|---|---|
| `docs/pxe-staging.md` | reference-based PXE staging, manifest, installer source requirements |
| `docs/pxe_onboarding.md` | publishing and running the host monitoring package |
| `docs/usb-provisioning.md` | USB device workflow, safety gates, recovery, hardware validation |
| `docs/tui.md` | the Textual console |
| `docs/api.md` | the importable automation API |
| `docs/credentials.md` | how preseed secrets are injected |
| `deploy/nfs/provisioning/README.md` | the content-store layout and the NFS staging script |
| `pxe/README.md` | the PXE service stack and menu layout |

## Development

```sh
pdm install
pdm run pytest          # 328 tests
pdm run ruff check
```

The suite never writes to a block device or starts a service: USB execution is exercised
through a fake subprocess runner and fixture disk documents, and the shipped GRUB template is
checked with `grub-script-check` when that binary is available. `tests/` carries one module per
subsystem (detection, staging, menus, preseed, packages, deployment, USB
discovery/safety/workflow, API, CLI, console) and `src/provisioning/` keeps the same
boundaries.
