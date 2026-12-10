# NFS provisioning content store

This tree is the on-disk layout of the shared content store. It is designed to be
copy-staged, whole, onto any NFS export whose mount permissions allow it:

```
rsync -a --delete-excluded deploy/nfs/provisioning/ <mount>/ugrub/
```

## Status

The control plane cannot reach the production export from the development
workstation, so this directory is **prepared, not deployed**. Nothing here has
been copied to the NFS server. To stage it, run `deploy/nfs/stage_nfs.sh` from a
host that has the export mounted (for example the Proxmox node `tc2`, which
mounts `192.168.2.119:/srv/nfs/iso` at `/mnt/pve/NFS-ISO`).

## Layout

```
provisioning/
├── media/                 source and staged media, one directory per category
│   ├── production/{debian,windows,rhel,freebsd}/
│   ├── security/kali/
│   └── diagnostics/ubcd/
├── manifests/media/       JSON manifests (one file per inventory snapshot)
├── profiles/debian/       preseed fragments and package lists
├── generated/             generated GRUB menus and preseed files
│   ├── usb/{bios,uefi}/
│   └── pxe/{bios,uefi}/
├── onboarding/            host monitoring package served at /onboarding/ (see
│                         docs/pxe_onboarding.md)
└── README.md              this file
```

## Naming conventions

* Media directory: `<distro>-<version>-<arch>` in lower case, for example
  `debian-13.3.0-amd64`, `kali-2025.2-amd64`. This matches the `media_id` in the
  manifest, so a directory always maps to exactly one record.
* ISO filenames are preserved verbatim from upstream. Do not rename them after
  staging: the manifest records the checksum and the menu references the name.
* Category and family directories are lower case and taken from
  `config/media-categories.toml` and `config/families.toml`.

## Manifest format

`manifests/media/<timestamp>.json` (and the live `media.json` used by menus):

```json
{
  "version": 1,
  "records": [
    {
      "media_id": "debian-13.3.0-amd64",
      "name": "Debian 13.3.0",
      "category": "production",
      "family": "debian",
      "distro": "debian",
      "version": "13.3.0",
      "arch": "amd64",
      "handler": "debian_installer",
      "iso_filename": "debian-13.3.0-amd64-netinst.iso",
      "iso_size": 790626304,
      "sha256": "<64 hex characters>",
      "capabilities": {"bios": true, "uefi": true, "usb": true, "pxe": true, "normal": true, "unattended": true},
      "profiles": ["collective-minimal", "collective-server", "collective-workstation"],
      "targets": {
        "usb": {"staged": true, "path": "images/production/debian/debian-13.3.0-amd64", "payloads": {"kernel": "payload/vmlinuz", "initrd": "payload/initrd.gz"}, "menu_entries": 4},
        "pxe": {"staged": true, "path": "media/pxe/production/debian/debian-13.3.0-amd64", "payloads": {"kernel": "payload/vmlinuz", "initrd": "payload/initrd.gz"}, "menu_entries": 4}
      },
      "payload_sources": {"kernel": "install.amd/vmlinuz", "initrd": "install.amd/initrd.gz"},
      "notes": []
    }
  ]
}
```

`targets` is deliberately per-target: media can be staged for USB while absent
from PXE, and the menu generators only read their own target.

## PXE keeps ISOs on the repository

PXE media is staged by reference: the manifest records `iso_mode: "reference"`
plus an absolute `source_iso`, and only the kernel/initrd payloads are written
here. Do not expect `.iso` files under `media/pxe/`; USB media is the only
target that stores complete images. See `docs/pxe-staging.md`.

## Staging rules

1. Inspect before staging: `ugrpc provision inspect --iso <file>`.
2. Add explicitly, per target: `--target usb|pxe|both`. There is no implicit
   "add everywhere".
3. Large media (live ISO root filesystems) are only extracted when
   `--with-live-root` is passed; the control plane refuses to generate a PXE
   entry for live media whose root filesystem is not available.
4. Checksums are computed during the copy and recorded; a mismatch aborts and
   removes the partial file.
5. Existing content is never overwritten without `--overwrite`.

## Generated versus manually maintained

| Path | Owner |
|---|---|
| `generated/` | generated; safe to delete and regenerate with `build-menu` |
| `preseed/` | generated from the profile registry |
| `media/` | populated by `add-media`; treat as deployment data |
| `manifests/` | generated; the authoritative inventory |
| `profiles/` | manually maintained, version controlled in the repository |
| `onboarding/` | version controlled here; copied by the PXE deployment plan and served at `/onboarding/` |

## Payload organisation

USB payloads are addressed through the loopback ISO: only the ISO plus the menu
are needed on the stick, and the kernel path is read from inside the image.
PXE payloads are extracted files served over HTTP:

```
media/pxe/<category>/<family>/<media-id>/
├── <original>.iso          kept for provenance and re-extraction
└── payload/
    ├── vmlinuz
    ├── initrd.gz
    └── filesystem.squashfs  live media only
```

## Checksums

Every record carries the SHA-256 of the source ISO. Verify a staged tree with
`ugrpc provision validate`; verify without the control plane with
`sha256sum` against the manifest values.

## Deployment workflow

```
# 1. on a workstation with the media
ugrpc provision inspect --iso debian-13.3.0-amd64-netinst.iso
ugrpc provision add-media --iso debian-13.3.0-amd64-netinst.iso --target both
ugrpc provision validate

# 2. publish to the content store
ugrpc provision deploy --target pxe --destination /mnt/pve/NFS-ISO/ugrub

# 3. services read from the store; they are never reconfigured by ugrpc
```

If the export is read-only from the staging host, stop and fix permissions on
the NFS server instead of staging elsewhere: a split-brain content store is
worse than a delayed deployment.
