#!/usr/bin/env bash
set -eu
rev=276e63de237518350ec16a2773e138a2d1dd3ff2
if [ ! -e "$1" ]; then
    git init "$1"
    git -C "$1" fetch --depth=1 https://github.com/lkl/linux.git "$rev"
    git -C "$1" checkout --detach FETCH_HEAD
fi
source_dir=$(cd "$(dirname "$0")/../linux" && pwd -P)
cd "$1"
[ "$(git rev-parse HEAD)" = "$rev" ] || { echo "Wrong LKL revision"; exit 1; }
geometry=4k
if [ "${4:-}" = root ] || [ "${4:-}" = persistence ]; then geometry=16k; fi
python3 "$source_dir/../tools/page-size.py" "$geometry"
python3 "$source_dir/../tools/empty-memfd.py"
export ARCH=lkl CROSS_COMPILE="$2" KCFLAGS="$3"
make defconfig
scripts/config -d NET -d BLOCK -d PCI -d KALLSYMS -d DEBUG_KERNEL -d DEBUG_INFO -d SLUB_DEBUG -d SECURITY -d NLS -d VIRTIO_MMIO -d STACKPROTECTOR -d LKL_HOST_MEMCPY -d LKL_HOST_MEMMOVE -d LKL_HOST_MEMSET -e PRINTK -e PROC_FS -e TMPFS -e MEMFD_CREATE
if [ -z "${4:-}" ] || [ "$geometry" = 16k ]; then scripts/config -e FILE_LOCKING; fi
if [ "$geometry" = 16k ]; then scripts/config -e INOTIFY_USER; fi
driver=()
if [ "${4:-}" = storage ] || [ "${4:-}" = durability ] || [ "$geometry" = 16k ]; then
    mkdir -p linxnu
    for name in Kbuild volume.c; do
        if [ ! -e "linxnu/$name" ]; then
            ln -s "$source_dir/$name" "linxnu/$name"
        fi
        [ "linxnu/$name" -ef "$source_dir/$name" ] || { echo "Unexpected driver source"; exit 1; }
    done
    driver=(drivers-y=linxnu/)
    if [ "$4" = durability ] || [ "$4" = persistence ]; then
        driver+=(LINXNU_DURABILITY=1)
    fi
    scripts/config -e BLOCK -e BLK_DEV -d BLK_DEV_RAM -e EXT4_FS -d XFS_FS -e BTRFS_FS -d VFAT_FS \
        -d VIRTIO_BLK -d BLK_DEV_NVME
    if [ "$geometry" = 16k ]; then scripts/config -e EXT4_FS_POSIX_ACL -e BTRFS_FS_POSIX_ACL; fi
fi
make olddefconfig
make -j"${JOBS:-4}" "${driver[@]}" all
