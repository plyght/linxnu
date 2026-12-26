This optional macOS check only compares metadata. Supply one known Linux GPT
`PARTUUID` as a canonical UUID on standard input to
`python3 tools/storage.py --preflight`. Keep it local. A filesystem UUID,
volume label or BSD device name cannot substitute for the partition UUID.
The tool prints neither the input nor any device details. A terminal may echo
typed input. Without arguments, the tool reports counts by partition type.

Exit status 0 means two metadata scans found the same single candidate.
**This check grants no block access.** Each scan uses only
`diskutil list -plist internal physical` and `diskutil info -plist` on
validated names from that list. The tool never mounts, unmounts, claims or
opens a device. It never launches a shell or asks for elevated access.

- Check the whole disk is internal, physical and GPT. Compare names, content,
  sizes and parent links. Reject duplicate GPT partition IDs and malformed,
  overlapping or unaligned reported byte ranges. Keep space for the GPT layout
  supported by [the fixture parser](../core/partition.c).
- Require a Linux data or ARM64 root type and an empty `MountPoint` in the
  selected slice's info. Reject contradictory mount or filesystem information,
  APFS, CoreStorage, LUKS, LVM and RAID indicators. The normal macOS APFS
  system partition can still be a sibling. Compare the candidate's identity,
  geometry and type between scans.
- A Linux type can hide encryption, LVM, a stale hibernation image, damaged
  metadata or an unrelated installation. Missing filesystem details remain
  unknown. A match cannot establish any filesystem state or rule out raw
  writers. Installation identity, GPT integrity, filesystem signatures,
  journal and mount dependencies all need separate checks.

Apple's [IOGUIDPartitionScheme](https://github.com/apple-oss-distributions/IOStorageFamily/blob/7edb88fbae296fb7c8ce2f64e115e116e566d51c/IOGUIDPartitionScheme.cpp#L648-L703)
derives a byte base and length from LBAs, uses the GPT type as the content
hint and publishes the entry UUID separately. [Disk Arbitration keys](https://github.com/apple-oss-distributions/DiskArbitration/blob/a542bda934211dc3c301bfdcc7f21349c4164a85/DiskArbitration/DADisk.h#L46-L68)
include media UUID, block size, whole and internal flags. The
[Asahi installer](https://github.com/AsahiLinux/asahi-installer/blob/09279fb91264160f8cb7960289370069bef479f9/src/diskutil.py#L48-L134)
uses `DiskUUID`, `PartitionMapPartitionOffset`, `Size`, `WholeDisk`,
`Internal` and `VirtualOrPhysical`. An [Apple silicon installer report](https://github.com/AsahiLinux/asahi-installer/issues/97)
also shows `ParentWholeDisk`, `PartitionMapPartition`, `DeviceBlockSize` and
an empty `MountPoint` on a physical slice. These observations do not establish
a stable diskutil schema or confirm how the current OS reports Linux slices.
The tests use only synthetic XML and binary plists. Missing required keys
block discovery.

The separate [reader](../loader/media.py) is experimental. For a trusted,
cleanly shut down Linux installation, `python3 -B loader/media.py --inspect`
accepts one GPT partition UUID on standard input. It requires the
`mac-media-inspect` build and an unprivileged macOS account that can already
open the selected partition. It has no elevation path. It rescans the
metadata around the open, checks the device node and passes the child
descriptor and selection record to a private inspection process. It never
opens the whole disk. It relies on the partition geometry reported by
macOS and cannot independently verify the parent's two GPT copies.

The [native verifier](../macos/attached.c) checks the IOKit ancestry, Linux
type, partition UUID, block size, offset and length. The [claim worker](../macos/lease.c)
holds a [Disk Arbitration claim](https://github.com/apple-oss-distributions/DiskArbitration/blob/a542bda934211dc3c301bfdcc7f21349c4164a85/DiskArbitration/DiskArbitration.h#L438-L485)
while the Linux filesystem code inspects the selected device. Reads require
a live claim and stay within the selected partition. The build contains no
block write callback. Linux uses read-only mounts with ext4 journal recovery
and Btrfs log replay disabled. It reads the program inventory and a bounded
set of executables and libraries. It accepts the report only after clean
unmount, identity recheck and claim release.

The physical reader refuses marked virtual test media and disks that are
already claimed. The test build accepts only a marked read-only disk image
and requires the parent to be unmounted. That build can request the release
of a claim held while macOS inspects a fresh image. A competing reader must
still receive a refusal from the active session.
The claim can coordinate cooperating clients. It cannot exclude independent
raw writers, establish a clean shutdown or make write-back safe. Do not use
the reader on a hibernated, damaged or concurrently used installation.
The authorization path for internal partition I/O remains unverified. macOS [sandbox and Full Disk Access
controls](https://developer.apple.com/documentation/security/accessing-files-from-the-macos-app-sandbox)
are separate from metadata discovery. A successful query cannot establish TCC
authorization or confer a raw descriptor. This check requests no security
changes.

After building the desktop and `mac-media-root` with the same Pond source,
`python3 -B loader/media.py --check-desktop` reads the same kind of PARTUUID
from standard input. The Linux file service verifies the shell and its
dependencies. The native Niri and Quickshell adapters compare the sizes and
digests of their required files on that mount without entering either
program. Other commands are checked as they run. An installed package with
a different build can fail even if its version number is the same.

For trusted compatible installations only, `python3 -B loader/media.py --desktop`
repeats that check, keeps the same claim and opens an AppKit session. It uses
fullscreen by default. `--window` and `--foot` select a window and the installed
Foot terminal. `--qt-egl` selects the GLES panel build for either the check or
the session. `--app-egl` selects the GLES command build at launch. Both GLES
builds require their separate targets. Programs run as part of the host user
session. Only use software and files you trust.

The two graphical clients see a private, read-only copy of the project's
Niri, Quickshell and font settings in Linux RAM. Bash still sees the installed
configuration. The session uses temporary runtime directories and reads
application files directly from the selected filesystem. There is no
write-back or partition import. The [configuration test](../tests/session_config.py)
uses `make arm-config-variants POND_SOURCE=build/pond` on a Linux development
host with the cached packages, e2fsprogs and btrfs-progs 6.14. It checks a
root missing the project settings and another with different installed settings.
