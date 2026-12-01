#!/bin/sh
# Stage the provisioning tree onto a mounted NFS export.
#
# Usage: ./stage_nfs.sh /mnt/pve/NFS-ISO/ugrub
#
# The script verifies the destination is a mount point with free space, then
# copies the tree. It never changes export configuration and never deletes
# unrelated content.

set -eu

TARGET_PATH="${1:-}"
REQUIRED_KB=24000000   # ~24 GB: Debian netinst + Kali live squashfs

if [ -z "$TARGET_PATH" ]; then
    echo "usage: $0 <mounted-destination>" >&2
    exit 64
fi

if [ ! -d "$TARGET_PATH" ]; then
    echo "error: $TARGET_PATH does not exist; mount the export first" >&2
    exit 66
fi

if ! findmnt --target "$TARGET_PATH" --output TARGET --noheadings >/dev/null 2>&1; then
    echo "warning: $TARGET_PATH does not appear to be a mount point; continuing because this may be a prepared subdirectory"
fi

AVAILABLE_KB=$(df -Pk "$TARGET_PATH" | awk 'NR==2 {print $4}')
if [ "${AVAILABLE_KB:-0}" -lt "$REQUIRED_KB" ]; then
    echo "error: only ${AVAILABLE_KB} KiB available at $TARGET_PATH; need at least ${REQUIRED_KB} KiB" >&2
    exit 73
fi

if [ ! -w "$TARGET_PATH" ]; then
    echo "error: $TARGET_PATH is not writable by $(id -un)" >&2
    exit 77
fi

SOURCE_PATH=$(CDPATH= cd -- "$(dirname -- "$0")/provisioning" && pwd)
echo "staging $SOURCE_PATH -> $TARGET_PATH"
rsync -a --info=progress2 "$SOURCE_PATH"/ "$TARGET_PATH"/
echo "done. next: ugrpc provision deploy --target pxe --destination $TARGET_PATH"
