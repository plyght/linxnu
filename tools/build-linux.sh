#!/usr/bin/env bash
set -eu
rev=276e63de237518350ec16a2773e138a2d1dd3ff2
if [ ! -e "$1" ]; then
    git init "$1"
    git -C "$1" fetch --depth=1 https://github.com/lkl/linux.git "$rev"
    git -C "$1" checkout --detach FETCH_HEAD
fi
cd "$1"
[ "$(git rev-parse HEAD)" = "$rev" ] || { echo "Wrong LKL revision"; exit 1; }
export ARCH=lkl CROSS_COMPILE="$2" KCFLAGS="$3"
make defconfig
scripts/config -d NET -d BLOCK -d PCI -d KALLSYMS -d DEBUG_KERNEL -d DEBUG_INFO -d SLUB_DEBUG -d SECURITY -d NLS -d VIRTIO_MMIO -d STACKPROTECTOR -d LKL_HOST_MEMCPY -d LKL_HOST_MEMMOVE -d LKL_HOST_MEMSET -e PRINTK -e PROC_FS -e TMPFS
if [ "${4:-}" = storage ]; then
    scripts/config -e BLOCK -e BLK_DEV -e BLK_DEV_RAM --set-val BLK_DEV_RAM_COUNT 1 \
        --set-val BLK_DEV_RAM_SIZE 16384 -e EXT4_FS -d XFS_FS -d BTRFS_FS -d VFAT_FS \
        -d VIRTIO_BLK -d BLK_DEV_NVME
fi
make olddefconfig
make -j"${JOBS:-4}" all
