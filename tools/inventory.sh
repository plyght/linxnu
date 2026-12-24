#!/bin/sh
# Metadata only. Does not enumerate identifiers, mount or open block devices.
set -eu
case "$(uname -s)" in
  Darwin)
    sw_vers
    sysctl hw.model hw.pagesize hw.memsize hw.logicalcpu kern.osrelease
    uname -v | awk '{print "XNU kernel target", $NF}'
    ;;
  Linux)
    printf 'Architecture %s, kernel %s, page size %s bytes\n' \
      "$(uname -m)" "$(uname -r)" "$(getconf PAGESIZE)"
    for target in / /home /boot /boot/efi; do
      if [ -d "$target" ]; then
        printf '%s filesystem ' "$target"
        findmnt -n -T "$target" -o FSTYPE
        if findmnt -n -T "$target" -o OPTIONS | grep -q 'subvol='; then
          echo '  uses a subvolume'
        fi
      fi
    done
    printf 'Session %s\n' "${XDG_SESSION_TYPE:-unknown}"
    if command -v lsblk >/dev/null; then
      echo 'Visible device types and filesystems (no names, labels or IDs)'
      lsblk -nr -o TYPE,FSTYPE | LC_ALL=C sort | uniq -c
    fi
    for driver in /sys/class/drm/card[0-9]*/device/driver; do
      if [ -L "$driver" ]; then basename "$(readlink "$driver")"; fi
    done
    ;;
  *) echo 'Expected macOS or Linux' >&2; exit 1 ;;
esac
