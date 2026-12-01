# USB hardware provisioning

`ugrpc provision deploy --target usb --device <node>` is the only supported way
to write a USB stick. It plans by default and touches hardware only when
`--execute` is combined with a device confirmation token.

## Commands

```
ugrpc provision usb-discover                     # read-only device inventory
ugrpc provision usb-inspect --device /dev/sdb    # identity + safety report
ugrpc provision usb-plan --device /dev/sdb       # destructive plan, no writes
ugrpc provision deploy --target usb --device /dev/sdb                 # plan only
ugrpc provision deploy --target usb --device /dev/sdb --execute --confirm <token>
```

`usb-discover`, `usb-inspect`, `usb-plan` and a bare `deploy --target usb
--device` never run `fdisk`, `mkfs`, `mount` or `grub-install`.

## What execution destroys

The whole selected disk: partition table, every existing partition, every
filesystem on it. The plan prints the exact partitions that will be replaced
before anything happens.

The layout itself is fixed:

| Partition | Size | Filesystem | Label | Mount |
|---|---|---|---|---|
| 1 | 300 MiB | FAT32 | EFI | `/boot/efi` under the mount root |
| 2 | 500 MiB | ext4 | SHARED | `shared/` under the mount root (created, not mounted) |
| 3 | remainder | ext4 | MULTIBOOT | mount root itself |

## Safety gates

Every gate is evaluated at plan time, at authorization time and again
immediately before each destructive phase.

| Gate | Refuses | Bypassed by `--allow-non-removable`? |
|---|---|---|
| whole disk | partition, loop, dm or raid nodes | no |
| removable media | fixed disks (`rm=0`, transport not `usb`) | yes, by design |
| stable identity | devices with no serial and no WWN | never |
| capacity | disks under 2 GiB | never |
| system disk | disk backing `/`, `/boot`, `/boot/efi`, `/efi`, `/usr`, `/var`, `/home` | never |
| active swap | disk backing an active swap device | never |
| mounted descendants | any mounted partition on the disk | never (workflow-owned mounts excluded) |
| stacked devices | LUKS, LVM, dm, md or multipath children | never |
| read-only | write-protected devices | never |

There is deliberately no `--force`, no `--yes`, and no flag that bypasses the
never-column. `--allow-non-removable` exists only because an internal SSD in a
USB enclosure may report `rm=0`; it still cannot skip the system-disk, swap,
mount or identity checks.

## Authorization

Two confirmations are required:

1. The operator types the device node (for example `/dev/sdb`).
2. The operator types the confirmation token, which is derived from the model,
   capacity and serial (or WWN), for example `ultrafit-16g-abcdef`.

On a terminal without `--confirm` the CLI prompts for both. Without a terminal,
`--confirm <token>` is mandatory; `--execute` alone is refused.

The token is checked against a fresh enumeration, and the full identity
(sysfs path, major/minor, capacity, serial, WWN, model) is snapshotted. Every
later phase re-enumerates and aborts on any difference, including a device that
was replugged onto a different kernel name.

## Execution order

1. revalidate identity and safety
2. `fdisk` partition table (script on stdin, no shell)
3. `udevadm settle`, then verify the kernel reports 3 partitions of the
   expected size
4. `mkfs.vfat` EFI, `mkfs.ext4` SHARED, `mkfs.ext4` MULTIBOOT
5. `blkid` each partition; verify filesystem type and label; take the UUID
6. mount MULTIBOOT at the mount root, EFI at `<root>/boot/efi`; verify the
   source of each mount with `findmnt`
7. stage menus, themes, preseed and media (menus are rendered with the verified
   UUID, never a guessed one)
8. `grub-install --target=i386-pc` and `--target=x86_64-efi --removable --no-nvram`
9. verify `boot/grub/grub.cfg`, `boot/grub/i386-pc` and
   `boot/efi/EFI/BOOT/BOOTX64.EFI`
10. unmount, newest first

## Failure handling

If a step fails:

* no later destructive step runs;
* the report names the failed command, its exit status and the last successful
  step;
* only mounts created by this workflow are unmounted;
* the partition table and any formatted partitions are reported as possibly
  modified;
* no automatic repair, re-format or partition-table restore is attempted.

## Manual validation procedure (not yet performed)

Hardware execution has **not** been validated on a physical device in this
repository's history. Run this procedure on a sacrificial stick before trusting
the workflow.

1. `pdm run ugrpc provision usb-discover` — note the device node, size, serial
   and confirmation token. Confirm the token is in the list and the device is
   `eligible yes`.
2. `pdm run ugrpc provision usb-inspect --device /dev/sdX` — confirm the
   identity line shows the physical stick and the safety report says PASS.
3. `pdm run ugrpc provision usb-plan --device /dev/sdX` — read every step,
   especially the `fdisk` and three `mkfs` lines. Confirm the partitions named
   are the ones you expect.
4. Record the current state for rollback: `lsblk -o NAME,SIZE,FSTYPE,LABEL,UUID,MOUNTPOINTS /dev/sdX`.
5. Execute:
   `sudo pdm run ugrpc provision deploy --target usb --device /dev/sdX --execute`
   and type the node, then the token, when prompted.
6. During execution watch for the per-step log lines. A failure prints the
   recovery report; do not re-run blindly, inspect with `usb-inspect` first.
7. After success verify on the host:
   * `lsblk -o NAME,SIZE,FSTYPE,LABEL,UUID /dev/sdX` shows
     `vfat EFI 300M`, `ext4 SHARED 500M`, `ext4 MULTIBOOT <rest>` and UUIDs.
   * `sudo mount /dev/sdX3 /mnt/check && ls /mnt/check/boot/grub` shows
     `grub.cfg`, `i386-pc/`, `themes/`; `ls /mnt/check/images` shows the staged
     ISO tree.
   * `grep fs-uuid /mnt/check/boot/grub/grub.cfg` shows the **same** UUID as
     `blkid /dev/sdX3`.
   * `ls /mnt/check/boot/efi/EFI/BOOT/BOOTX64.EFI` exists.
   * `sudo umount /mnt/check`.
8. Boot a test machine from the stick in UEFI mode, confirm the themed menu
   appears with Production / Security / Diagnostics and the OS entries.
9. Repeat in legacy BIOS mode.
10. Boot one unattended entry far enough to confirm the preseed URL/path is
    fetched (`Alt+F2`, check `/var/log/syslog` for preseed fetching).

Record the outcome in this file before calling the workflow validated.

## Recovery

The workflow never repartitions to recover. If a run stops half way:

1. `ugrpc provision usb-inspect --device /dev/sdX` to see what exists now.
2. `sudo umount /mnt/ugrub/boot/efi /mnt/ugrub` if anything is still mounted.
3. Re-run the plan from step 3; a fresh run rewrites the partition table from
   scratch, which is the intended recovery path.
4. If the device is no longer detected, power-cycle it and re-inspect before
   doing anything else.
