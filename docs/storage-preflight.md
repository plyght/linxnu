When you are already running ARM64 Linux, you can check the installation
locally from this repository with `python3 -ISB loader/aurora.py`. Use your
regular account. No build or network connection is needed. The check reads
the kernel's mount list and looks up 190 known files under `/usr`, including
Bash, Niri, Quickshell, Qt for the Pond panel, fonts and keyboard data.
It never opens a disk device, starts those programs or changes a package.
It reports only the storage category, counts, build names and a short list
of known package paths. Device names and account details stay out of the report.

Exit status 0 means all 190 files matched one build and Linux reported a
recognized layout. Status 1 indicates mismatches, unreadable files or an
unconfirmed layout. Status 2 means the check could not run. A mapped
root, including encrypted storage, can have matching files while remaining
inaccessible to the Mac reader. Keep the installation as it is if a check
fails. This comparison cannot prove a clean shutdown, inspect filesystem
metadata, verify every app or confirm access from macOS. Files could also
change before launch. The Mac repeats its own checks on the selected volume.

The optional macOS preflight only compares metadata. Supply one known Linux GPT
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
`mac-media-inspect` build and an unprivileged macOS account. By default
that account must already have read access to the selected partition. It rescans the
metadata around the open, checks the device node and passes the child
descriptor and selection record to a private inspection process. It never
opens the whole disk. It relies on the partition geometry reported by
macOS and cannot independently verify the parent's two GPT copies.

[Apple's storage driver](https://github.com/apple-oss-distributions/IOStorageFamily/blob/7edb88fbae296fb7c8ce2f64e115e116e566d51c/IOMediaBSDClient.cpp#L3636-L3664)
creates device nodes with default owner `root`, group `operator` and mode
`0640`. The driver can override those defaults. An ordinary account may
therefore see the partition in Disk Utility and still lack read access.

The optional `--authorize-read` flag requests a single read-only handle
using the macOS [authopen command](https://keith.github.io/xcode-man-pages/authopen.1.html).
It works only from a foreground macOS terminal as a regular user. It is
experimental and follows [Apple's guidance for interactive tools](https://developer.apple.com/forums/thread/708765).
The ordinary launcher never requests authorization automatically. The
terminal asks only for the partition UUID. Use only the system dialog for
any authentication. macOS controls whether a dialog appears.

After two matching metadata scans, the tool passes the selected child path
to `/usr/libexec/authopen -stdoutpipe`. The launcher accepts exactly one
read-only descriptor, checks the device identity and rescans the metadata
before the reader can use it. Cancellation, a timeout or a rejected handle
stops the operation. The desktop runs without administrator privileges.
The offline tests pass real temporary file descriptors over a private socket.
They never request authorization. Whether macOS will grant access to an
internal Linux partition on a particular machine remains unknown.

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
macOS [sandbox and Full Disk Access
controls](https://developer.apple.com/documentation/security/accessing-files-from-the-macos-app-sandbox)
are separate from metadata discovery. A successful query cannot establish TCC
authorization or confer a raw descriptor. This check requests no security
changes.

After building the desktop and `mac-media-root` with the same Pond source,
`python3 -B loader/media.py --check-desktop` reads the same kind of PARTUUID
from standard input. The Linux file service verifies the shell, every
prepared executable and script, and the dependencies each needs. The Niri
and Quickshell adapters verify the files they need on the same mount.
No installed program runs during this check. The report counts matching
commands, lists up to twelve mismatches and identifies the first failed
graphical file when available. A version number alone cannot confirm a match.

The `--inspect` report also compares the six libraries that vary between
builds. It suggests a profile only if all six match and lists any missing
eligible Bash, Niri or Quickshell commands. Use `--check-desktop` with a
matching build to check the remaining required files before launching.

The desktop CI jobs use `LINXNU_DESKTOP_PACKAGES=aurora`. This selects
[Aurora's signed December 26 snapshot](https://github.com/aurora-silicon/alarm-aurora/releases/tag/testing-20261226.3)
for libinput, libpipewire and Mesa's libgbm, plus Arch Linux ARM zlib 1.4
and systemd-libs 263. The other files come from the
[pinned Arch Linux ARM packages](../loader/desktop_packages.json).
Use a fresh project build directory and export the same setting for each
build step on Linux and macOS. The default is `arch`. Changing the build
profile never installs packages on the Linux partition.

The [Arch minimal installer](https://github.com/aurora-silicon/alarm-aurora/releases/tag/payload-arch-minimal-51664456842)
uses systemd-libs 262.3 and a Btrfs block group tree. The read-only Linux
reference build read the original filesystem, ran Bash and Python and
verified the full image digest after unmount. With `aurora-262`, all 93
of the 117 desktop files present on the image matched. The other 24 were
absent, including Niri and Quickshell. This image alone cannot start the
desktop.

A separate desktop run used a generated, compressed Btrfs image with
the installer’s two 262.3 libraries, a block group tree and sibling
`root` and `home` subvolumes. The Linux reference build ran under
QEMU user mode with software rendering. All 77 prepared commands matched.
Niri and Quickshell used the in-memory settings, Pond opened its calendar
and a Wayland app, and Bash read the regular user's existing home document.
The complete image digest matched after shutdown. This exercise covers the
read-only session. It does not measure Mac GPU performance or physical SSD
access.

To build with `LINXNU_DESKTOP_PACKAGES=aurora-262`, start from the verified
installer's regular `root.img` file. After preparing `build/root.s` on macOS,
run `make mac-inspect` and then
`python3 -B loader/installed.py --aurora-libs path/to/root.img`.
On Linux use `make arm-inspect` and add
`--reader build/ref-inspect --runner qemu-aarch64` to the Python command.
Omit the runner on ARM64. This checks the library names, sizes and pinned
digests for libsystemd and libudev. Only after clean unmount does it cache
those two files in `build/aurora-262/`. Each build directory needs these
inputs. A different version stops the import.

The graphical file check accepts a library link only if its basename matches
the versioned file from the package in the same directory. This includes
the nine Qt 6.12.1 libraries used by the Pond panel. It also recognizes
the Arch keyboard data link from `/usr/share/X11/xkb` to
`/usr/share/xkeyboard-config-2`. The verifier opens the expected destination
with further links and mount crossings disabled and checks the file contents.
An updated package can still cause a mismatch. Keep the installed package
and prepare a matching adapter before trying to start the desktop.

Use `--check-desktop --foot` to require the installed terminal. A mismatch
in a required program stops the launch. A mismatch in an optional command
keeps it and its dependent apps out of the menu. A successful check covers
only this build's files and selected options. It cannot establish that an
arbitrary installed program will run or that the physical volume is safe to
write. The reader requires a clean unmount and claim release before reporting
success. The attachment tests forcibly stop a reader on a disposable device,
reacquire the claim and compare the backing image digest.

Use `--user NAME` with either desktop mode to select an existing Linux
account. The file service checks the local passwd record, requires a unique
regular UID from 1000 to 60000, a nonzero primary GID up to 60000, a Bash
login shell and a home directory at `/home/NAME`. The Linux session drops
supplementary groups, uses that UID and GID, and checks the read-only flag
on the opened home directory. That check also applies when home lives on a
separate Btrfs subvolume. A rejected account stops the session. Without
`--user` the Linux library uses UID 0. The macOS process always runs as an
unprivileged user. Selecting a Linux account grants no additional disk access.

For trusted compatible installations only, `python3 -B loader/media.py --desktop`
repeats that check, keeps the same claim and opens an AppKit session. It uses
fullscreen by default. `--window` and `--foot` select a window and the installed
Foot terminal. `--qt-egl` selects the GLES panel build for either the check or
the session. `--pond-sidebar` selects that build with the Pond sidebar.
`--app-egl` selects the GLES command build at launch. Both GLES
builds require their separate targets.

For the optional Metal path, also build `make mac-metal-buffers POND_SOURCE=build/pond`.
Add `--metal-buffers` to `--desktop` to select both GLES builds and require
Metal transfers. Before reading the partition ID, the launcher verifies
the local signatures and checks Metal support in Niri, Quickshell and the
graphics command runner. A failed check stops the launch. The partition
stays read-only and the same installed file checks apply. Programs run as
part of the host user session. Only use software and files you trust.

The two graphical clients see a private, read-only copy of the project's
Niri, Quickshell and font settings in Linux RAM. Bash still sees the installed
configuration. The session uses temporary runtime directories and reads
application files directly from the selected filesystem. There is no
write-back or partition import. The [configuration test](../tests/session_config.py)
uses `make arm-config-variants POND_SOURCE=build/pond` on a Linux development
host with the cached packages, e2fsprogs and btrfs-progs 6.14. It checks a
root missing the project settings and another with different installed settings.
