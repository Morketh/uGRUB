# Multiboot USB Drive With GRUB2 Bootloader

<p align="left">
  <a href="https://github.com/adi1090x/uGRUB#prepare-the-usb-drive" target="_blank"><img alt="undefined" src="https://img.shields.io/badge/Preparation-red?style=for-the-badge"></a>
  <a href="https://github.com/adi1090x/uGRUB#install-grub2-on-the-usb-flash-drive" target="_blank"><img alt="undefined" src="https://img.shields.io/badge/Installation-green?style=for-the-badge"></a>
  <a href="https://github.com/adi1090x/uGRUB#configuration" target="_blank"><img alt="undefined" src="https://img.shields.io/badge/Configuration-blue?style=for-the-badge"></a>
  <a href="https://github.com/adi1090x/uGRUB#menu-entries" target="_blank"><img alt="undefined" src="https://img.shields.io/badge/Menu%20Entries-purple?style=for-the-badge"></a>
  <a href="https://github.com/adi1090x/uGRUB#changing-themes" target="_blank"><img alt="undefined" src="https://img.shields.io/badge/Theming-orange?style=for-the-badge"></a>
</p>


The ultimate guide to install and configure `grub2` bootloader on USB Flash Drive to boot multiple ISO files.

![img](previews/stylish.png)

It's a headache to format your USB again and again just to try out a new Linux distribution or when you want to install another distribution, **Distrohoppers** can feel the pain. This guide may help you with that situation. In this guide, I'm trying to explain how you can install and configure grub2 bootloader on an USB thumb drive and then boot multiple Linux ISOs with it. So, follow this guide if you want to create one. I'll also tell you how you can boot the Linux ISO from an installed Linux OS later in this guide.

## Prepare the USB drive

You need to boot into a Linux based operating system for this. I'm assuming that you've already done that. If not, first boot into a Linux environment (eg: Ubuntu live cd). I'm using ***Arch Linux*** here to perform these operations. Now follow the steps below :

**1.** Insert your USB Flash Drive and find out your USB. Open the terminal and enter the `lsblk` command...
```
$ lsblk
NAME        MAJ:MIN RM   SIZE RO TYPE MOUNTPOINT
sda           8:0    1  29.3G  0 disk 
└─sda1        8:1    1  29.2G  0 part 
nvme0n1     259:0    0 238.5G  0 disk 
├─nvme0n1p1 259:1    0   100M  0 part /boot
├─nvme0n1p2 259:2    0    16M  0 part 
├─nvme0n1p3 259:3    0    80G  0 part 
├─nvme0n1p4 259:4    0 101.8G  0 part 
├─nvme0n1p5 259:5    0    41G  0 part /
├─nvme0n1p6 259:6    0   512M  0 part 
├─nvme0n1p7 259:7    0    14G  0 part 
└─nvme0n1p8 259:8    0     1G  0 part 
```
You'll get similar output. As you can see in the output above, **/dev/sda** is my USB drive. On your system, it may be different (like `/dev/sdb`, `/dev/sdc`). You can recognize your USB by it's size (mine is 32GB). ***Be careful here...***

**2.** Now, to modify disk, we need root access. To gain root, type...
```
$ sudo su
```

**3.** Now format your USB Flash Drive to use a single partition. Open a terminal and type...
```
# fdisk /dev/sdX
```
> Replace **`X`** with your actual usb device (eg: `/dev/sdb`)

* You'll see something similar to this :
```
Welcome to fdisk (util-linux 2.36).
Changes will remain in memory only, until you decide to write them.
Be careful before using the write command.


Command (m for help): 
```
> **`Warning : All the data on the USB drive will be lost here.`**

- Type **`d`** to delete the existing partition (repeat this step if you have multiple partitions)
```
Command (m for help): d
Selected partition 1
Partition 1 has been deleted.
```

- Type **`n`** to create a new partition
```
Command (m for help): n
Partition type
   p   primary (0 primary, 0 extended, 4 free)
   e   extended (container for logical partitions)
```

- Type **`p`** for primary partition
```
Select (default p): p
```

- Type **`1`** to create the first partition
```
Partition number (1-4, default 1): 1
```

- Press **`Enter`** to use the default value as first cylinder
```
First sector (2048-61341695, default 2048): 
```

- Press **`Enter`** again to use the default value as the last cylinder
```
Last sector, +/-sectors or +/-size{K,M,G,T,P} (2048-61341695, default 61341695): 
```
  
- Type **`a`** for mark partition as active (sets bootable flag)
```
Command (m for help): a
Selected partition 1
The bootable flag on partition 1 is enabled now.
```

- Type **`t`** (for partition type) and then Type **`c`** (to use fat32 partition)
```
Command (m for help): t

Selected partition 1
Hex code or alias (type L to list all): c
Changed type of partition 'Linux' to 'W95 FAT32 (LBA)'.
```

- And, Finally... Type **`w`** to write the changes and close `fdisk`
```
Command (m for help): w
The partition table has been altered.
Calling ioctl() to re-read partition table.
Syncing disks.
```


**4.** Now, Let's create a Fat32 Filesystem on the USB Flash Drive...
```
# umount /dev/sdX1

# mkfs.vfat -F 32 -n Multiboot /dev/sdX1
mkfs.fat 4.1 (2017-01-24)
mkfs.fat: warning - lowercase labels might not work properly with DOS or Windows
```
> Ignore `lowercase labels` warnings. Remember to replace **`X`** with your USB device.

## Install Grub2 on the USB Flash Drive

We have successfully prepared our USB Flash Drive to install grub bootloader on it. Now let's install it, follow the steps below carefully. If you use the wrong syntax, you will receive an error stating _"Installation is impossible. Aborting"_ or something similar.

* Mount the partition you've just created on your USB drive
```
# mount /dev/sdX1 /mnt
```

* Now, find out whether the host (system) is booted in `UEFI` or `BIOS` mode. The easiest way is to check to see if `/sys/firmware/efi` exists. If it does not exist, you booted using traditional BIOS.
```
# ls -ld /sys/firmware/efi
drwxr-xr-x 5 root root 0 Nov 14  2020 /sys/firmware/efi
```
As you can see, the directory `/sys/firmware/efi` exists on my system, which means my host is booted into `UEFI` mode. Now install grub accordingly...

**`If Grub2 64 bit UEFI x86_64-efi is installed on the Linux host, then type...`**
```
# grub-install --force --removable --target=x86_64-efi --boot-directory=/mnt/boot --efi-directory=/mnt /dev/sdX
```

**`If Grub2 32 bit UEFI i386-efi is installed on the Linux host, then type...`**
```
# grub-install --force --removable --target=i386-efi --boot-directory=/mnt/boot --efi-directory=/mnt /dev/sdX
```

**`If Grub2 BIOS i386-pc is installed on the Linux host, then type...`**
```
# grub-install --force --removable --target=i386-pc --boot-directory=/mnt/boot /dev/sdX
```

* If you've selected the right options, you'll see `Installation finished.` ie: for me its...
```
Installing for x86_64-efi platform.
Installation finished. No error reported.
```

* You can varify the installation by listing the contents of `/mnt`
```
# ls -l /mnt/boot/grub 
total 80
drwxr-xr-x 2 root root 16384 Nov 13 18:04 fonts
-rwxr-xr-x 1 root root  1024 Nov 13 18:04 grubenv
drwxr-xr-x 3 root root 16384 Nov 13 18:04 themes
drwxr-xr-x 2 root root 32768 Nov 13 18:04 x86_64-efi

# ls -l /mnt/EFI/BOOT 
total 128
-rwxr-xr-x 1 root root 131072 Nov 13 18:04 BOOTX64.EFI
```

* That's it. Grub installed on the USB drive. Unmount the partition...
```
# umount /dev/sdX1
```
> Remember to replace **`X`** with your USB device in the commands above.

Reboot your Computer, and enter your Boot Menu. Set the Boot Order to boot from the USB Device. Save your changes and Reboot. If all goes well, you should be presented with the Grub2 command line interface like this...

![img](previews/grub.png)

## Configuration

Just installing grub bootloader is not enough to boot the ISOs, We've to configure grub to load the bootable files from the ISO. Well Lucky you, I've already done that for you. I've configured grub to have nice themes with distro logo, added a lot of menu entries to boot various ISO files. However, there's a bit of configuration you need to do before you can actually boot an ISO. Follow the steps below to finish the config for you : 

- First, Clone this repository in your home directory
```
$ cd $HOME
$ git clone --depth=1 https://github.com/adi1090x/uGRUB.git
```

- Mount the bootable USB we've created using a file manager to avoid performing further operations as `root`

- Copy everything from `grub` directory of repository to `/boot/grub` in the USB drive
```
$ cd ~/uGRUB
$ cp -rf grub/* /path/to/USB/boot/grub
```
> Replace `path/to/usb` with path your USB mounted on. You can get that with `lsblk` command.

- Confirm the MULTIBOOT filesystem label exists. The template finds the media
  by label, so there is no UUID to edit:
```
$ sudo blkid
/dev/sdX3: ... LABEL="MULTIBOOT" ...
```

- Add menu entries. Either let the generator write the whole configuration:
```
$ ugrpc provision build-menu --target usb
```
  or append entries to the copied `grub.cfg` by hand (see below). If you repartition
  by hand, format the data partition with `mkfs.ext4 -L MULTIBOOT`; any other
  label means the template falls back to the device GRUB was loaded from and
  prints a warning on screen.

### Menu Entries

Before adding or modifying menu entries in our config file, first we need to understand it's format. Below is a skeleton of a simple grub menu entry - 

```
1  menuentry "TITLE" --class ICON {
2      set root='(hd0,PARTITION)'
3      set isofile="PATH/TO/ISO"
4      loopback loop $isofile
5      linux (loop)/KERNEL iso-scan/filename=${isofile} KERNEL_ARGUMENTS
6      initrd (loop)/MICROCODE (loop)/INITRD
7  }
```

- `Line 1` is the beginning of a menuentry, replace ***TITLE*** and ***ICON*** according to the ISO.
- `Line 2` specifies the root partition, where the bootloader looks for the ISO file.
- `Line 3` is the path of the ISO.
- `Line 4` creates a loopback device for the ISO.
- `Line 5` loads the kernel from the loop, and passes various kernel arguments.
- `Line 6` loads initial ramdisk file and microcode (eg : `amd-ucode.img`) if available.
- `Line 7` ends the menu entry.

**Example Entry** : According to format above, this is the menu entry for Ubuntu ISO...
```
menuentry "Ubuntu 20.04 Live ISO" --class ubuntu --class linux {
    set root='(hd0,1)'
    set isofile="/ubuntu-20.04.1-desktop-amd64.iso"
    loopback loop $isofile
    linux (loop)/casper/vmlinuz boot=casper iso-scan/filename=${isofile} quiet splash vt.global_cursor_default=0 loglevel=2 rd.systemd.show_status=false rd.udev.log-priority=3 sysrq_always_enabled=1 cow_spacesize=1G
    initrd (loop)/casper/initrd
}
```

**`How to find the path of the kernel, initrd and the kernel arguments needed to boot the ISO properly?`**

You can mount the ISO file and look at its contents to get this information. for example, i'm going to mount the Ubuntu ISO and look for kernel, initrd and kernel arguments :

```
$ sudo mount -o loop ubuntu-20.04.1-desktop-amd64.iso /mnt
[sudo] password for aditya:
mount: /mnt: WARNING: source write-protected, mounted read-only.

$ ls -l /mnt
total 93
dr-xr-xr-x 1 root root  2048 Jul 31 22:18 boot
dr-xr-xr-x 1 root root  2048 Jul 31 22:18 casper
dr-xr-xr-x 1 root root  2048 Jul 31 22:17 dists
dr-xr-xr-x 1 root root  2048 Jul 31 22:18 EFI
dr-xr-xr-x 1 root root  2048 Jul 31 22:18 install
dr-xr-xr-x 1 root root 34816 Jul 31 22:18 isolinux
-r--r--r-- 1 root root 42622 Jul 31 22:21 md5sum.txt
dr-xr-xr-x 1 root root  2048 Jul 31 22:17 pics
dr-xr-xr-x 1 root root  2048 Jul 31 22:17 pool
dr-xr-xr-x 1 root root  2048 Jul 31 22:17 preseed
-r--r--r-- 1 root root   231 Jul 31 22:17 README.diskdefines
lr-xr-xr-x 1 root root     1 Jul 31 22:17 ubuntu -> .

$ ls -l /mnt/casper
total 2154482
-r--r--r-- 1 root root      56693 Jul 31 22:13 filesystem.manifest
-r--r--r-- 1 root root       2890 Jul 31 22:13 filesystem.manifest-minimal-remove
-r--r--r-- 1 root root       3839 Jul 31 22:13 filesystem.manifest-remove
-r--r--r-- 1 root root         11 Jul 31 22:13 filesystem.size
-r--r--r-- 1 root root 2103640064 Jul 31 22:13 filesystem.squashfs
-r--r--r-- 1 root root        833 Jul 31 22:16 filesystem.squashfs.gpg
-r--r--r-- 1 root root   90821026 Jul 31 22:13 initrd
-r--r--r-- 1 root root   11662080 Jul 31 22:13 vmlinuz
```

Here, we can see that the kernel is `vmlinuz` and initrd is `initrd`, both in **`casper`** directory. You can look for the kernel arguments the same way, by printing the content of config files in `boot` & `isolinux` directories.
```
$ cat /mnt/boot/grub/loopback.cfg 
menuentry "Ubuntu" {
	set gfxpayload=keep
	linux	/casper/vmlinuz  file=/cdrom/preseed/ubuntu.seed maybe-ubiquity iso-scan/filename=${iso_path} quiet splash ---
	initrd	/casper/initrd
}
menuentry "Test memory" {
	linux16	/install/mt86plus
}
```

Now, let's get back to our config file, there are many entries already added to the config file, but they are commented out with a `!`, you need to uncomment the menu entry before using it for the selected ISO. Replace `/path/to/iso` with the path of your ISO file.

**Available Menu Entries :** `Archcraft OS`, `Arch Linux`, `Antergos`, `BlackArch`, `Manjaro`, `Elementary OS`, `Ubuntu/Kubuntu/Xubuntu`, `Kali Linux`, `Deepin OS`, `Linuxmint`, `Fedora`, `Zorin OS`, `Tiny Core` and Android based OS `Remix OS`, `Phoenix OS`, `Androidx86`.

> Some ISO files don't boot with loopback method, in this case you need to extract the ISO to boot that OS. For example : Androidx86, Puppy Linux, Porteus OS, etc.

## Changing Themes

There are already four themes available for this config, but you can add your own themes if you want. If you want to change between currently installed themes, just replace every instance of previous theme name with new theme name in these lines of config file.
```
...
loadfont ($root)/boot/grub/themes/Stylish/dejavu_32.pf2
loadfont ($root)/boot/grub/themes/Stylish/dejavu_sans_12.pf2
loadfont ($root)/boot/grub/themes/Stylish/dejavu_sans_14.pf2
loadfont ($root)/boot/grub/themes/Stylish/dejavu_sans_16.pf2
loadfont ($root)/boot/grub/themes/Stylish/dejavu_sans_24.pf2
loadfont ($root)/boot/grub/themes/Stylish/dejavu_sans_48.pf2
loadfont ($root)/boot/grub/themes/Stylish/terminus-12.pf2
loadfont ($root)/boot/grub/themes/Stylish/terminus-14.pf2
loadfont ($root)/boot/grub/themes/Stylish/terminus-16.pf2
loadfont ($root)/boot/grub/themes/Stylish/terminus-18.pf2
insmod jpeg
insmod png
set theme=($root)/boot/grub/themes/Stylish/theme.txt
...
```

For example, to use **Tela** theme, replace every instance of `Stylish` with the `Tela`. If you want to use a different theme, make sure you load every font correctly.

|Stylish|Tela|
|--|--|
|![img](previews/stylish.png)|![img](previews/tela.png)|

|Slaze|Vimix|
|--|--|
|![img](previews/slaze.png)|![img](previews/vimix.png)|

### Boot ISO from installed Linux OS

Well, Now you know how to add a menu entry to boot an ISO file. You can boot the ISO file the same way from an installed Linux OS. It's helpful when you just want to try out a distro, or when you don't have an USB arround or when you want to install the ISO on a USB drive. All you need to do is, Add the menu entry to `/etc/grub.d/40_custom` file and update the grub config file. For Example :

```
$ sudo vim /etc/grub.d/40_custom
```

```
#!/bin/sh
exec tail -n +3 $0
# This file provides an easy way to add custom menu entries.  Simply type the
# menu entries you want to add after this comment.  Be careful not to change
# the 'exec tail' line above.

menuentry 'ISO : Archcraft OS' --class archcraft {
  set root='(hd0,5)'
  set isofile='/home/aditya/ISO/archcraft-2020.10.02-x86_64.iso'
  set imgdevpath='/dev/disk/by-uuid/7b2f8d44-676f-47ae-8f0f-c5245fe19e0e'
  loopback loop $isofile
  linux (loop)/arch/boot/x86_64/vmlinuz-linux archisodevice=/dev/loop0 img_dev=$imgdevpath img_loop=$isofile earlymodules=loop quiet splash vt.global_cursor_default=0 loglevel=2 rd.systemd.show_status=false rd.udev.log-priority=3 sysrq_always_enabled=1 cow_spacesize=1G
  initrd (loop)/arch/boot/amd-ucode.img (loop)/arch/boot/x86_64/archiso.img
}
```

```
$ sudo grub-mkconfig -o /boot/grub/grub.cfg
```

### FYI

- If you manage to boot your favorite Linux ISO or updated a menu entry, You can create a Pull Request to add that menu entry here to help other people.
- Open an issue if you want a menu entry for a specific OS, I may or may not do that but hopefully someone else does.
- Not every menu entry is tested, but you got the idea how to make it work for you.
- Also there is a small bug in NixOS multiboot for live iso files. This can be easily fixed by following [this wiki](https://nixos.wiki/wiki/NixOS_Installation_Guide/multibootusb).
- That's all, Have Fun.

***

## Universal USB and PXE provisioning platform

This fork keeps the original USB multiboot workflow and adds a networked PXE
backend. Both targets are driven by one Python control plane, so the media
inventory, OS classification, provisioning profiles and menu model are shared:
USB is not deprecated and PXE is not a replacement for it.

Everything that differs between machines - endpoints, network segment, theme,
filesystem label, detection rules and unattended profiles - is declared in
`config/` and described under [Configuration](#configuration). Nothing is read
from environment variables, nothing is carried over between runs, and the same
files drive the CLI, the console and the automation API.

### Layout

```
src/provisioning/             control plane (inspect, classify, stage, plan, render)
config/                       the four declarative configuration files
profiles/debian/              preseed fragments and package manifests
pxe/                          compose stack for dnsmasq (proxy DHCP), TFTP and HTTP
deploy/nfs/                   provisioning content store layout and staging script
docs/                         staging, USB hardware, console and API references
state/                        local workspace: staged media, manifests, generated menus
```

| File | Governs |
|---|---|
| `config/pxe.toml` | HTTP/TFTP endpoints, network, menu theme and timeout, USB mount root and label, ISO source repository |
| `config/families.toml` | distribution detection rules and the family/category they map to |
| `config/media-categories.toml` | top-level menu sections and their order |
| `config/profiles.toml` | unattended profiles and the preseed/package fragments they compose |

The workspace (`state/` in a checkout, or whatever `--root` names) holds
`media/<target>/<category>/<family>/<media-id>/`, `manifests/media.json`,
`generated/<target>/<firmware>/grub.cfg` and `preseed/<profile>.cfg`.

### Requirements

Python 3.13 or newer, and `pdm` to install it. The control plane itself needs
only `pycdlib`, which parses ISO9660 and El Torito images in-process, so
inspecting, classifying and staging media needs neither root nor any
distribution tooling. The three interfaces differ only in what you install:

```
ugrpc                    CLI, installed with the package
ugrpc tui                console, needs the optional Textual group
provisioning.api         importable, no extra dependency
```

The physical USB workflow is the only part that touches hardware. It needs
root and the tools it plans with: `fdisk`, `udevadm`, `blkid`, `findmnt`,
`mkfs.vfat`, `mkfs.ext4`, and `grub-install` with both the `i386-pc` and
`x86_64-efi` targets installed.

PXE needs `docker` and `docker compose` for `pxe/compose.yaml`. The service
stack additionally needs bootloader binaries that this project deliberately
does not ship or fabricate; `generated/pxe/tftp-manifest.txt` lists them and
how to produce them.

### Installation

```sh
git clone https://github.com/Morketh/uGRUB.git
cd uGRUB
pdm install                 # control plane, CLI and dev tools
pdm install -G tui          # add the Textual console
pdm run ugrpc --version
```

### Quick start

```sh
pdm install
pdm run ugrpc provision inspect --iso images/linux/debian/debian-13.3.0-amd64-netinst.iso
pdm run ugrpc provision add-media --iso images/linux/debian/debian-13.3.0-amd64-netinst.iso --target both
pdm run ugrpc provision validate
pdm run ugrpc provision deploy  --target pxe
```

`add-media` inspects, classifies, stages, records a checksum and regenerates the
menus for the targets you name. `--target usb`, `--target pxe` and
`--target both` are explicit; nothing is deployed to a target you did not ask
for. Partitioning is never automatic: `deploy --target usb --destination <mount>`
writes files into a stick you prepared yourself, and
`deploy --target usb --device <node>` runs the gated hardware workflow below.

### Configuration

Four TOML files under `config/` are the entire configuration surface. They are
re-read on every invocation: nothing is cached between runs and nothing is read
from environment variables, so editing a file and re-running a command is the
whole workflow. A missing `config/pxe.toml` falls back to the defaults below; a
malformed file, or a known key holding the wrong type, is an error rather than a
silent fallback.

#### `config/pxe.toml`

| Key | Default | Meaning |
|---|---|---|
| `[http] base` | empty (this host) | HTTP origin (host[:port], no scheme) the PXE menus and preseed URLs point at; empty resolves the address this host holds |
| `[http] port` | `80` | Port that origin is published on; used only while `base` is empty |
| `[http] media_prefix` | `/media` | HTTP path the staged media is served under |
| `[http] preseed_prefix` | `/preseed` | HTTP path composed preseed files are served under |
| `[http] root` | `/srv/ugrub` | container path the content store is mounted at |
| `[http] iso_root` | `/srv/iso` | container path the source ISO repository is mounted at |
| `[http] themes_root` | `/srv/themes` | container path the repository GRUB themes are mounted at |
| `[tftp] server` | `192.168.2.104` | address advertised to clients as the TFTP server |
| `[tftp] bootfile` | `grubnetx64.efi` | bootfile at the TFTP root; `shimx64.efi` with a signed `grubx64.efi` when Secure Boot is enforced |
| `[network] interface` | `vmbr0` | server interface on the provisioning segment |
| `[network] network` | `192.168.2.0` | network address for the dnsmasq proxy-DHCP range |
| `[network] netmask` | `255.255.255.0` | netmask for that range |
| `[menu] theme` | `Stylish` | theme directory under `grub/themes` |
| `[menu] timeout` | `10` | menu timeout in seconds |
| `[menu] auto_boot` | `false` | let every menu level time out instead of waiting for a keypress |
| `[menu] boot_path` | `[]` | labels selected top-down when `auto_boot` is on, e.g. `["Production", "Debian", "Debian 13.3.0", "Unattended Collective Installer", "Server"]` |
| `[usb] mount_root` | `/mnt/ugrub` | default mount root for the physical USB workflow |
| `[usb] label` | `MULTIBOOT` | data partition label; the USB template finds its media by this label |
| `[sources] mount` | empty | read-only ISO repository, for example an NFS mount |
| `[sources] http_prefix` | empty | HTTP path the HTTP container serves that repository on |

`[sources]` is the only pair with interacting values. Both empty is the normal
case: the installer fetches packages from its configured mirror, and nothing in
the repository is referenced. Both set adds `fetch=http://<http.base><http_prefix>/<iso>`
to live media entries so the live root filesystem can be pulled from the
original image; only then must the HTTP container also mount that repository
read-only. Setting just one of the two has no effect: `add-media` refuses a live
image whose root would be unserved, and a deployment plan warns for a record
already staged that way.

#### `config/families.toml`

Two tables. `[families.<id>]` declares the family shown in menus and its
`label`, `description` and `id_like` list. `[distros.<id>]` maps a distribution
to a `family` and `category` and supplies the evidence used to recognise it:

```toml
[distros.debian]
family = "debian"
category = "production"
label = "Debian"
volume = ["^debian"]                 # regexes against the ISO volume id and file name
markers = ["install.amd/vmlinuz"]    # paths that must exist inside the image
```

Detection is ordered: an explicit `--distro`/`--family`/`--category` override
wins, then a `volume` pattern match (case-insensitive, against the volume
identifier plus the file name), then `markers`. A volume match outranks a
marker-only match and the number of marker hits breaks ties. Shipped rules cover
`debian`, `ubuntu`, `kali`, `pika`, `rhel`, `rocky`, `almalinux`, `fedora`,
`windows`, `freebsd` and `ubcd`; anything else is classified as `unknown`,
which `validate` and menu generation report rather than render. Adding a
distribution is a rule block here, not a code change.

A distribution that ships several products for one version and architecture
declares them under `editions`, so the media identifier can tell the products
apart:

```toml
[distros.ubuntu.editions.desktop]
volume = ["(^|[-_ ])desktop([-_ ]|$)"]

[distros.ubuntu.editions.server]
volume = ["ubuntu[-_ ]server", "(^|[-_ ])live[-_ ]?server([-_ ]|$)"]
```

Edition rules are ordered; the first one whose patterns match the volume
identifier or file name supplies the `edition` segment of the media id and the
record, so Ubuntu 24.04.4 Desktop and Server register as
`ubuntu-24.04.4-desktop-amd64` and `ubuntu-24.04.4-server-amd64` instead of
colliding. Distributions without edition rules keep the short
`distro-version-arch` identifier, and a record whose evidence matches no
edition keeps it too.

Identifiers belong to records, not to rules: re-adding an image that is already
registered (same file name, byte size and classification) reuses the identifier
that record was registered under, so media registered before an edition rule
existed stays addressable and `--overwrite` updates that record instead of
creating a second one beside it. A different image of the same release - a
Desktop ISO next to the registered Server one - still gets its own edition
identifier.

#### `config/media-categories.toml`

One table per top-level menu section. `label` is what GRUB shows, `order` sets
the sequence (a missing `order` sorts last), `description` is used in reports:

```toml
[categories.production]
label = "Production"
order = 10
description = "General purpose operating system install media."
```

Category ids named by distro rules and by `--category` must exist here; an
override naming an unknown category is refused.

#### `config/profiles.toml`

The unattended registry. Menus never scan `profiles/` for preseed files, so a
profile that is not registered here cannot appear in any menu:

```toml
[[profile]]
id = "trinitycore-bnet"
family = "debian"
label = "TrinityCore BNet"
description = "Debian 13 LVM build for the TrinityCore BNet VM."
preseed  = ["profiles/debian/trinitycore-bnet.cfg"]
packages = []
```

A profile may leave `packages` empty when its preseed already carries
`pkgsel/include`; the composed document is what the installer reads, and every
statement in it must stay on one line because d-i does not continue a value
across a backslash break. A second `late_command` would be ignored, since later
fragments win per question.

`preseed` fragments are composed in the listed order and later files win on
duplicate keys; `packages` lists are merged, de-duplicated and rendered as
`pkgsel/include`. Paths are relative to the repository root. The composed
document is validated before any menu can reference it, and
`ugrpc provision add-profile` appends a block to this file, reloads the
registry and restores the original file unchanged if validation rejects the
result; `--dry-run` prints the block instead.

### Command reference

```
ugrpc [--repo PATH] [--root PATH] [--log-level LEVEL] [--json] provision <command> [options]
```

| Global option | Default | Meaning |
|---|---|---|
| `--repo PATH` | the checkout containing the package | repository root holding `config/`, `profiles/` and `grub/themes` |
| `--root PATH` | `<repo>/state` | content store: staged media, manifest, generated menus, preseed |
| `--log-level LEVEL` | `warning` | one of `debug`, `info`, `warning`, `error` |
| `--json` | off | machine-readable output; accepted before or after the command name on every command that supports it |

Every command is a thin wrapper over `provisioning.api`, so the console and the
API produce the same plans. Commands never start or reconfigure a service, and
never touch a block device without the device workflow's token.

```
inspect      --iso PATH [--with-live-root] [--category C] [--family F] [--distro D] [--json]
             classification, payloads and evidence; writes nothing

add-media    --iso PATH [--name NAME] [--with-live-root] [--overwrite] [--dry-run]
             [--category C] [--family F] [--distro D] [--target usb|pxe|both] [--json]
             stages, checksums and registers the image, then regenerates menus

remove-media --media-id ID [--yes] [--dry-run] [--target usb|pxe|both] [--json]
             --yes is mandatory unless --dry-run is given

list-media   [--target usb|pxe|both] [--json]
             the registry, one row per media item, with staged targets

list-profiles [--target usb|pxe|both] [--json]
             the profile registry with family, label and (in JSON) validity

add-profile  --id ID --family F [--label L] [--description D]
             [--preseed PATH ...] [--packages PATH ...] [--dry-run]
             appends to config/profiles.toml and rolls back if validation fails

validate     [--target usb|pxe|both] [--json]
             manifests, profiles, preseed composition and GRUB references; exit 2 on any problem

build-menu   [--target usb|pxe|both] [--theme T] [--timeout N] [--uuid U] [--label L]
             [--http-base HOST:PORT] [--tftp-server ADDR] [--dry-run]
             writes generated menus and preseed files only

deploy       [--target usb|pxe|both] [--destination PATH] [--dry-run]
             [--device NODE] [--execute] [--confirm TOKEN] [--mount-root PATH]
             [--allow-non-removable] [--theme T] [--uuid U] [--label L]
             [--http-base HOST:PORT] [--tftp-server ADDR] [--json]
             applies a validated plan: PXE into --root (or --destination),
             USB into a mounted root, or the physical USB workflow with --device

usb-discover [--json]
             read-only list of whole disks with eligibility and tokens

usb-inspect  --device NODE [--allow-non-removable] [--json]
             identity, partitions and every safety verdict; exit 2 if refused

usb-plan     --device NODE [--mount-root PATH] [--allow-non-removable] [--theme T]
             [--uuid U] [--label L] [--http-base HOST:PORT] [--tftp-server ADDR] [--json]
             the full destructive plan, never executed

tui          [--workspace dashboard|media|profiles|usb|pxe|history|settings]
             the Textual console; exits 1 with the install hint if Textual is absent
```

`--theme`, `--timeout`, `--uuid`, `--label`, `--http-base` and `--tftp-server`
override `config/pxe.toml` for one invocation only and never write back to it.
`--uuid` takes precedence over `--label` in the USB root search, and both are
irrelevant to the networked menu, which addresses its server by HTTP and TFTP.

`deploy --target usb` without `--device` requires `--destination`; with
`--device` it prints the plan unless `--execute` and a confirmation token
(`--confirm`, or an interactive terminal that asks for the node and the token)
are also given. `deploy --target pxe` writes into the content store named by
`--root`/`--destination` and prints the host actions it did not take.

Exit codes are the same for every command:

| Code | Meaning |
|---|---|
| 0 | success, including a plan printed without execution |
| 1 | runtime failure: unreadable ISO, missing source, failed workflow step, I/O error |
| 2 | invalid request or state: validation problems, unknown override, refused device, wrong or missing token, identity change, malformed configuration |

### USB hardware

Writing a stick is a separate, gated operation:

```sh
pdm run ugrpc provision usb-discover                  # read-only inventory
pdm run ugrpc provision usb-inspect --device /dev/sdb # identity + safety report
pdm run ugrpc provision usb-plan --device /dev/sdb    # full destructive plan
sudo pdm run ugrpc provision deploy --target usb --device /dev/sdb --execute
```

The three-partition layout (300 MiB EFI, 500 MiB SHARED, remainder MULTIBOOT),
both `grub-install` targets and the theme deployment live in
`src/provisioning/deployment/usb_device/`; there is no second implementation.
Execution requires a confirmation token derived from the device's model,
capacity and serial, is refused for system disks, active swap, mounted
partitions, stacked devices and unstable identities, and revalidates that
identity before every destructive phase. Menu UUIDs come from `blkid` after
formatting, never from a guess.

See `docs/usb-provisioning.md` for the safety gate table, the failure report
format and the manual hardware validation procedure (not yet performed).

### Three interfaces, one control plane

```
              ProvisioningApplication  (src/provisioning/api)
                          |
        +-----------------+------------------+
        |                 |                  |
      ugrpc            ugrpc tui         import provisioning.api
      (CLI)          (Textual console)     (automation)
```

* **CLI** — `ugrpc provision ...`, fully usable headless.
* **Console** — `ugrpc tui [--workspace usb|pxe|...]`, a Textual application
  with dashboard, media library, profiles, USB and PXE workspaces, operation
  history and settings. Textual is optional: `pdm install -G tui`, or
  `pip install 'ugrub-provisioning[tui]'`. Without it the command exits 1 with
  the install hint and nothing else breaks.
* **Automation API** — `from provisioning.api import ProvisioningApplication`,
  typed services and dataclass results for scripts and external tools.

All three call the same services, so a plan produced by the API is the plan the
CLI prints and the console previews, and USB safety gates live below every
interface. See `docs/tui.md` and `docs/api.md`.

The console never starts, stops or reconfigures a service, and it cannot format
a device without the same identity-derived token and revalidation the CLI
requires.

### Storage model

USB copies complete ISOs onto the stick. PXE does not copy them at all: the
original images stay on their repository (a read-only NFS mount in the intended
deployment), and the content store keeps only the manifest, the extracted
kernel/initrd and the generated configuration. A Debian netinst therefore costs
about 35 MB instead of 790 MB. Point PXE at the repository with `[sources]` in
`config/pxe.toml`; see `docs/pxe-staging.md` for the layout, the installer
source requirements (Debian mirror versus live-media fetch) and the limits.

### Menu model

Menus are generated from the media manifest, not from directory names:

```
Production
└── Debian
    └── Debian 13.3.0
        ├── Install normally
        └── Unattended Collective Installer
            ├── Server
            ├── Workstation
            └── Minimal
Security
└── Kali
Diagnostics and Recovery
└── UBCD
```

Unattended entries come from `config/profiles.toml` only. Profiles are composed
from preseed fragments, package lists and per-role automated settings; the
composer applies "later fragment wins" override semantics and validates the
result before any menu can reference it.

### PXE

The `pxe/` directory holds a three service compose stack that is never started by
`ugrpc`: `http` (nginx serving media, preseed and the network GRUB menu), `tftp`
(bootloader payloads) and `dnsmasq` (proxy DHCP, `dhcp-range=...,proxy`, no
leases). The HTTP server block is generated from `config/pxe.toml` into
`generated/pxe/nginx.conf`, so the URL prefixes in the menus and the locations
nginx serves come from one place. Each service has its own container name and
configuration, so `docker compose up -d --no-deps <service>` changes exactly one
of them. See `pxe/README.md`.

Network boot support is decided per image from evidence, not assumed: live media
needs its root filesystem (`--with-live-root`) and images whose kernel lives
inside an El Torito image (for example PikaOS) are refused rather than faked.

### Safety

* No command formats, partitions or mounts a device.
* No command starts, restarts or reconfigures a service.
* No credential, password hash or SSH key is generated or served.
* Existing media is never overwritten without `--overwrite`; removal requires
  `--yes` or `--dry-run`.

### Troubleshooting and recovery

* `ugrpc provision validate` is the single consistency check: it validates the
  manifest, the profile registry, preseed composition and every GRUB reference,
  lists all problems and exits 2. Run it after editing anything under `config/`.
* A plan warning is not a failure. It names something the control plane cannot
  verify from here: a live root that has to be fetched over HTTP, a source that
  moved, or an installer that depends on a mirror.
* A source ISO that disappeared is reported by `validate` and by the `iso-sources`
  diagnostic. Re-run `add-media --overwrite` or fix `[sources]`; do not hand-edit
  the manifest.
* A USB run that stopped half way: `usb-inspect` first, unmount the mounts the
  workflow created, then re-run the plan. A fresh run rewrites the partition
  table and is the intended recovery path - see
  `docs/usb-provisioning.md` for the full procedure.
* A refused device names the gate that refused it. `--allow-non-removable`
  relaxes only the removable-media check; system-disk, swap, mounted-descendant,
  identity, capacity and stacked-device gates cannot be bypassed.
* `--log-level debug` traces configuration resolution and staging. The console
  shows the same record under its history workspace, which is
  `state/history/operations.jsonl`.

### Development

```sh
pdm install
pdm run pytest          # 245 tests
pdm run ruff check
```

The suite never writes to a block device or starts a service: USB execution is
exercised through a fake subprocess runner and fixture disk documents, and the
shipped GRUB template is checked with `grub-script-check` when that binary is
available. `tests/` carries one module per subsystem - detection, staging,
menus, preseed, packages, deployment, USB discovery/safety/workflow, API, CLI
and console - and `src/provisioning/` keeps the same boundaries.
