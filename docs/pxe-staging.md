# Reference-based PXE staging

PXE never duplicates ISO files into the content store. The original images stay
on their repository (a read-only NFS mount is the expected case); the content
store holds only the manifest, the extracted kernel and initrd, and the
generated configuration.

```
NAS (read-only)              content store                  PXE client
  debian-13.3.0.iso   --->   manifests/media.json    --->   TFTP: loaders
                             media/pxe/.../payload/         HTTP: kernel, initrd,
                               vmlinuz, initrd.gz              preseed, menus
```

## What is stored where

| Item | Location | Notes |
|---|---|---|
| Source ISO | its repository, unchanged | never copied, never modified |
| Kernel, initrd | `<store>/media/pxe/.../payload/` | extracted from the ISO |
| Live squashfs | not stored by default | fetched from the source ISO when served, or extracted with `--with-live-root` |
| Manifest | `<store>/manifests/media.json` | records `iso_mode` and the absolute `source_iso` |
| Generated menus | `<store>/generated/pxe/{bios,uefi}/grub.cfg` | reference the payloads only |

A measured example: a 790 MB Debian netinst leaves a 35 MB store footprint
(4.6 %), with zero `.iso` files under the store.

## Manifest

USB and PXE record their staging mode independently:

```json
"targets": {
  "usb": {"staged": true, "path": "images/production/debian/debian-13.3.0-amd64",
          "iso_mode": "copy", "source_iso": "", "payloads": {"kernel": "payload/vmlinuz"}},
  "pxe": {"staged": true, "path": "media/pxe/production/debian/debian-13.3.0-amd64",
          "iso_mode": "reference",
          "source_iso": "/mnt/nas/iso/debian-13.3.0-amd64-netinst.iso",
          "payloads": {"kernel": "payload/vmlinuz", "initrd": "payload/initrd.gz"}}
}
```

Older manifests without `iso_mode`/`source_iso` load unchanged and default to
`iso_mode: "copy"`.

## Repository configuration

```toml
[http]
base = ""                # empty: use this host's own address

[sources]
mount = "/mnt/nas/iso"   # where the originals live, read-only
http_prefix = "/iso"     # path the HTTP container serves that mount on
```

`base` is resolved from `[network] interface` (falling back to the interface
carrying the default route) when it is left empty, so the menus can never
advertise an address the server does not hold. Set it only to publish a
different address, such as a reverse proxy.

Leave both `[sources]` keys empty when the installer fetches from a mirror (the
normal Debian netinst case). With both set, live media entries point at the
original ISO:

```
linux  (http,192.168.2.210)/media/pxe/.../payload/vmlinuz        boot=live fetch=http://192.168.2.210/iso/kali-linux-2025.2.iso
```

The HTTP container must mount the repository read-only as well, for example
`- /mnt/nas/iso:/srv/iso:ro`. The generated `generated/pxe/nginx.conf` aliases
`[sources] http_prefix` onto `[http] iso_root`, so the URL a menu emits and the
location nginx serves are configured in one place; installing the container
mount remains host configuration.

## Installer source requirements

**Debian netinst (`debian_installer`)** — PXE boots kernel + initrd and the
installer fetches packages from the mirror configured in the preseed
(`mirror/http/hostname`, `mirror/suite`). The ISO is *not* needed at install
time; it was only the payload source. A plan warning states this explicitly so
nobody assumes the ISO is being served.

**Ubuntu casper / Debian live (`casper_live`, `debian_live`)** — the live root
filesystem must be reachable at boot. Two supported paths:

1. publish the repository (`[sources]` above) so `fetch=` can pull the original
   ISO over HTTP; or
2. stage with `--with-live-root`, which extracts `filesystem.squashfs` into the
   content store (large; defeats the storage saving).

Without either, `add-media` refuses the media and the planner warns, because
kernel and initrd alone cannot boot a live image.

## Limitations

* Kernel and initrd are still extracted and stored (tens of MB), because TFTP
  and HTTP cannot cheaply serve them from inside an ISO image.
* A vanished or unreadable source is reported by `ugrpc provision validate` and
  by the PXE diagnostics check `iso-sources`, not at boot.
* Reference staging assumes the source path is stable across reboots. If the
  NAS mount point moves, re-run `add-media --overwrite` or edit the manifest.
* No automatic download or copy of ISO files happens anywhere.
