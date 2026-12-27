When you are already running ARM64 Linux, you can check the installation
locally from this repository with `python3 -ISB loader/aurora.py`. Use your
regular account. No build or network connection is needed. The check reads
the kernel's mount list and looks up 187 known files under `/usr`, including
Bash, Niri, Quickshell, Qt for the Pond panel and keyboard data.
For split Btrfs mounts it also checks up to 16 KiB of `/etc/fstab`.
It compares the two filesystem UUIDs, subvolume paths and mount options.
If the entries specify subvolume IDs, those must match the running
kernel's mount list. Only the partition reader can compare the UUIDs
with the filesystem itself.
It never opens a disk device, starts those programs or changes a package.
It reports only the storage category, counts, build names and a short list
of known package paths. Device names and account details stay out of the report.

Exit status 0 means all 187 files matched one build and Linux reported a
recognized layout. Status 1 indicates mismatches, unreadable files or an
unconfirmed layout. Status 2 means the check could not run. A mapped
root, including encrypted storage, can have matching files while remaining
inaccessible to the Mac reader. Keep the installation as it is if a check
fails. This comparison cannot prove a clean shutdown, inspect filesystem
metadata, verify every app or confirm access from macOS. Files could also
change before launch. The Mac repeats its own checks on the selected volume.

The [native installer](https://github.com/aurora-silicon/aurora-installer/blob/f3b9df5745025ddc7dcfc0087171cd0c9f19f9f0/macOS/Sources/AuroraAppleInstallerApp/OnePage/OnePageInstallerView.swift#L309-L317)
starts with encryption off for Arch in that revision.
[Aurora first boot](https://github.com/aurora-silicon/aurora-platform/blob/94ff350e9f6370fc8ecc8263f1b17cd84c3f77af/README.md#L33-L38)
can encrypt the root partition during setup. The downloadable Btrfs image
does not establish the format of an installed system. If the Mac reader
sees a LUKS signature on the selected partition, it stops before mounting.
It never asks for a Linux password. Leave encryption in place.

[Aurora](https://github.com/aurora-silicon/aurora-installer/blob/f3b9df5745025ddc7dcfc0087171cd0c9f19f9f0/macOS/Sources/AuroraAppleInstaller/NativeOSPartitions.swift#L321-L338)
can use the Linux data partition type for both Boot and Root. Use the
GPT partition ID of the filesystem mounted at `/` in Linux. The smaller Boot
partition, the filesystem UUID inside Btrfs and the GPT partition ID are
separate. The optional macOS preflight only compares metadata. Supply one known Linux GPT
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

If you are already on macOS, the partition launcher also accepts `--choose`
for read-only operations. It compares two scans of disk metadata before
listing eligible unmounted partitions by size and offset in the foreground
terminal. It checks again after your selection. The list does not reveal
device names or UUIDs. Size and order alone cannot establish identity.
Press Return to cancel if you are unsure. To see the selected partition's
ID after the desktop and account pass setup, explicitly request it with
`python3 -B loader/media.py --setup --choose --show-partuuid --user NAME --authorize-read`.
Keep the terminal output private. The ID is withheld on a failed check.
Writable launches require the full PARTUUID and reject `--choose`.

For a smaller read-only check, run
`python3 -B loader/media.py --probe --choose --authorize-read` from the
source directory in a native Apple silicon terminal. This builds a
small verifier with Apple’s command line tools. It needs no Linux kit,
network, Linux username or graphical session. It checks and claims the
selected unmounted child through IOKit and Disk Arbitration and reads
up to four 4 KiB blocks for filesystem headers. It never mounts or writes.
It recognizes a LUKS signature and checks the supported ext4 or Btrfs
headers. Only a confirmed release yields a filesystem result. A matching
header alone cannot distinguish Boot from Root, verify an account or
predict whether a write will succeed.

- Check the whole disk is internal, physical and GPT. Compare names, content,
  sizes and parent links. Require matching partition IDs from both
  `diskutil list` and `diskutil info`. Reject duplicate GPT partition IDs and malformed,
  overlapping or unaligned reported byte ranges. Keep space for the GPT layout
  supported by [the fixture parser](../core/partition.c).
- Some [Apple Fabric SSDs](https://github.com/AsahiLinux/asahi-installer/issues/97)
  report `VirtualOrPhysical` as `Unknown`. That case requires a disk from
  the same internal physical list, a matching Apple ANS controller path,
  4,096-byte blocks, nonremovable solid-state media and consistent child
  metadata. The controller check accepts the NVMe class and the
  `AppleANS3CGv2Controller` recorded in [Aurora's M1 Pro disk inventory](https://github.com/aurora-silicon/aurora-installer/tree/19101ac5a0ddf1fc20ea8ede8fde8ef9adcaf2ec/macOS/Tests/AuroraAppleInstallerTrustCoreTests/Fixtures/m1-pro-2026-09-28/converged-before).
  An explicit virtual device always fails the physical check.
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
The automated tests use synthetic XML and binary plists. Replaying
[Aurora's M1 Pro inventory](https://github.com/aurora-silicon/aurora-installer/tree/f3b9df5745025ddc7dcfc0087171cd0c9f19f9f0/macOS/Tests/AuroraAppleInstallerTrustCoreTests/Fixtures/m1-pro-2026-09-28/converged-before)
returned two Linux data candidates. Missing required keys block discovery.

The [partition launcher](../loader/media.py) defaults to read-only access. For a trusted,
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

For a partition-only build on Apple silicon, use the Xcode command line
tools, Python 3 with XZ support, curl and GnuPG. Start in the project
directory as an ordinary Mac user in a foreground terminal. Replace
`NAME` with your existing Linux username. Use only a trusted, cleanly
shut down installation with a verified backup.

If the source bundle includes `linux-inputs.zip`, leave that ZIP intact.
Setup verifies its size, SHA-256 and the matching `lab/root.c` before
unpacking anything or asking for a partition. This keeps an older kit
from silently omitting newer mount checks. Use this setup command in
place of the first command below.

```sh
python3 -B loader/media.py --setup --kit linux-inputs.zip --user NAME --authorize-read
```

This kit contains six build inputs from [run 52071959549](https://github.com/plyght/linxnu/actions/runs/52071959549).
They are the three Linux assembly files, the Arch and Aurora indexes
and the keyboard map. The Mac components compile from the current source.
The kit works without GitHub CLI authentication or an unexpired Actions
run. Internet access is still needed for ANGLE, Pond and missing packages.
The ZIP is 8,464,692 bytes and its SHA-256 is
`7f5c25bb9d8ca3609f1cd5a57cd3808ce97f2d7b878c173e88023d040a3f4ca9`.

During the read-only check, setup looks in
`/usr/share/pond-interface/shell` for 40 Pond controls and assets.
It accepts the [Pond 0.3.1 package sources](https://github.com/bflycomputer/pond-interface/tree/7438954f7788082409d0ceb2b57d25d84a77cb7c)
and [the pinned revision](https://github.com/bflycomputer/pond-interface/tree/259c8bdf6525ef02fb39860ad6ade832765e3aad).
Every component and directory must belong to root and deny group
and other users write access. Links and partial sets are ignored. The
older release needs two changes in memory for window icons and plain
text notifications. After verifying identical hashes for the resulting
set and releasing the Linux partition, setup caches those components in
`build/pond` on the Mac. Missing or customized sets use the pinned project
sources. No QML is written to Linux. This reuses the sidebar controls,
calendar, workspace map and notification views within the Linxnu session.
The wallpaper still uses the pinned revision. The full installed Pond
session and its background services remain unsupported.

For a fresh Git checkout without a kit, sign into the GitHub CLI for
setup. Both setup methods use the same launch command.

```sh
python3 -B loader/media.py --setup --user NAME --authorize-read
python3 -B loader/media.py --pond --user NAME --authorize-read
```

The first command prepares and verifies the desktop. The second opens it
fullscreen with Metal. Each command asks once for the Linux GPT partition
UUID. Keep that value local. Neither command requests write access or
creates a Linux disk image. On the expanded Pond sidebar, **Home · Read-only**
or **Home · Read/write** shows the Linux mount flags for the account's
home directory. Add `--terminal` to the launch for interactive Bash in
the panel. It uses a private terminal, Readline and session history.
It skips Bash startup files and leaves the history file alone.
If Nano is installed, add `--require nano` at setup and run
`nano -I filename` from the interactive panel. With Mg, use
`--require mg` and `mg -n filename`. These commands skip editor startup
files. Both use the installed Linux editor even when Foot is absent.
For a separate Foot terminal, use `--foot` during setup and launch.
Add `--window` to the launch for a window that can be resized.

The panel reports its size to the Linux terminal, between 40 and 192
columns and 12 and 72 rows. It renders text and cursor movement in the
alternate screen. On exit the Bash scrollback returns. A read-only
mount still blocks edits to the home directory. Use a file in `/tmp`
for temporary work in that mode.

<a id="clipboard"></a>
The optional `--clipboard` flag works in a window or fullscreen. The Mac
clipboard stays separate until you press a shortcut in the focused window.
Command+Shift+V offers the current Mac text to Linux apps. Any app in
that session can then request it, including X11 clients. Command+Shift+C replaces the Mac
clipboard with the current Linux clipboard text. This works on read-only
and writable mounts. macOS can deny pasteboard access.

The bridge accepts one plain UTF-8 string of up to 65,536 bytes. It skips
images, files and ASCII control characters other than tabs and line endings.
Use Ctrl+Shift+C and Ctrl+Shift+V for copy and paste inside the terminal.
In the panel you can select text within one row. Its paste shortcut skips
control characters, multiline text and lines over 4,095 UTF-16 units.
Neither Mac shortcut sends Return. Only transfer text you want to share.

The separate `--drag-out` flag allows one file at a time from Linux to a Mac
app that accepts file promises. Try PCManFM with Pond in a window. Hold the
mouse button while dragging the file onto the arrow in the upper right.
Check the name on the Mac drag label, then drop into a Finder folder.
Escape cancels the Mac drag. Keep Pond open until the transfer finishes.
The original remains on Linux. Editing in Linux never needs this option.

The drag source supplies the name and path. Use it only with trusted
Linux apps. The file must be a regular file under the selected account's
home, owned by that account, with one link and at most 64 MiB. The bridge
refuses hidden paths, symbolic links, directories writable by other users
and files whose identity or modification times change during transfer.
It reads the open Linux file after a Wayland drop and an AppKit request.
The Mac writes a private temporary file, checks the transfer and publishes
the copy with mode 0600 without replacing an existing name. It copies
the contents only. A crash can leave a partial hidden file on the Mac.
The checks exercise the Wayland gesture and file promise delegate.
Dragging between real windows in Finder still needs a Mac test.

For the reverse direction, `--drag-in` requires `--pond --read-write`.
Drag one local file into the window and check for **Copy to your Linux
home**. The entire window targets the Linux account’s home directory.
The folder shown in a file manager has no effect. Keep the window open
until the Mac reports the result. The Mac source stays in place.
This option is independent of `--drag-out` and the text clipboard.

The [Mac window](../macos/file_drop.m) accepts a single visible, regular
file owned by the Mac user, up to 64 MiB. It rejects links, aliases,
promises, folders and names containing colons or path separators.
The [launcher](../tools/file_drop.py) reads the file on the Mac.
It writes the contents to a private temporary file in the Linux home,
syncs and compares the data, then uses Linux rename with
`RENAME_NOREPLACE` and syncs the directory. The result belongs to the
Linux account with mode 0600. The Mac file descriptor, metadata and
extended attributes stay on the Mac. If a transfer is interrupted, check
the Linux home for a new file or a hidden `.linxnu-` file before retrying.
The [transfer check](../tests/finder_drop.py) covers a binary file,
an existing name, rejected requests and a fresh read-only mount.

Setup gets the verified build inputs and builds a reader before asking
for the partition. Before compiling the desktop, the reader checks 184
installed graphics files against all five profiles. These include Niri,
Quickshell, their libraries, Qt plugins and keyboard data. The check returns
file fingerprints and status codes for fixed package paths. Setup lists
missing, different or unreadable paths from the closest profile. It
also shows the expected package versions for those files. Keep the
installed packages as they are. Setup prepares Bash separately from
the installation. On Aurora 262 it also checks libsystemd and libudev
against their pinned hashes and links.
After releasing the partition it caches those libraries and the prepared
command code on the Mac, compiles the desktop and checks Metal. It then
reopens the partition read-only to verify the files and the user's home.
macOS may request authorization for both reads. Setup stops on a mismatch
in any required program. It never installs packages on Linux.

Setup selects up to 64 commands by default. Use `--setup 24` to limit
selection to 24. Repeat `--require NAME` to require particular commands. Setup retrieves
the signed Arch support package before inspection for explicitly requested
Python commands. If a required script needs that package and it is missing,
setup releases the partition before fetching it. Setup then checks the
installation again read-only. macOS may ask for authorization again.
An uncached optional Python entry can be skipped. If
the GitHub download is unavailable, add `--archives DIR` to setup with
`darwin-assembly.zip`, `root-data.zip`, `program-data.zip` and
`desktop-index.zip` from the same successful run. It still verifies the
revision, lengths and digests online. Run setup again after package
changes. A different desktop index needs a fresh checkout.

To build and inspect in separate steps, use the commands below. Only
the inspection command in this block opens a partition.

```sh
export LINXNU_DESKTOP_PACKAGES=aurora
make partition-inputs
make mac-media-inspect
python3 -B loader/media.py --inspect --authorize-read
```

`partition-inputs` retrieves assembly, operand indexes and keyboard data
from one successful [main workflow](https://github.com/plyght/linxnu/actions/workflows/check.yml)
matching the checkout's commit. It checks each ZIP against GitHub's digest
and refuses to overwrite different files. These artifacts expire after
seven days. The command needs authenticated `gh` access. For downloaded
Actions ZIPs, `python3 -B tools/partition_inputs.py --archives DIR` checks
the same metadata online and reads the archives by their original names.
The Linux build remains available without GitHub artifacts.

If inspection cannot identify a matching profile, stop. If it reports
`aurora-262` or `aurora-262-zlib-ng`, run the read-only `--aurora-libs`
step below first. Use a fresh build directory, export the indicated profile
before `make partition-inputs` and keep it set throughout. For profiles
other than `aurora`, the Mac generates the desktop index locally.

To prepare the installed commands and verify the desktop, supply the
partition UUID locally at each prompt. Replace `NAME` with the regular
Linux username. The default selection favors shell tools, file operations
and installed desktop apps. Use repeated `--require NAME` options to make
particular commands mandatory.

```sh
make mac-partition
python3 -B loader/media.py --prepare-commands 24 --require cat --authorize-read
make mac-media-selected
python3 -B loader/media.py --check-desktop --selected --pond-sidebar --user NAME --authorize-read
```

The command preparation step reads the selected partition under a
read-only claim. Bash counts toward the limit,
as does each required command. The reader tries to fill spare slots with
other compatible executables and scripts. After clean unmount and release,
the build stores adapted executable code and verification data locally in
`build/media-selected.*`. Keep these files private. No home directory,
filesystem image or writable copy of the installation is created.

The build requires the desktop inputs, `build/root.s`, `build/persistence.s`
and `build/session-config.s` described below. Add `--selected` to the
desktop launch to use this set in either mount mode. Its command runner
chooses GLES automatically when needed. A successful build only establishes
that the adapter can prepare those programs. They can still depend on
unimplemented Linux behavior. Niri, Quickshell and their libraries still
need to match the graphical build. After a Linux package update, repeat
preparation and the read-only check if any files no longer match.

The desktop CI jobs use `LINXNU_DESKTOP_PACKAGES=aurora`. This selects
[Aurora's signed December 26 snapshot](https://github.com/aurora-silicon/alarm-aurora/releases/tag/testing-20261226.3)
for libinput, libpipewire and Mesa's libgbm, plus Arch Linux ARM zlib 1.4
and systemd-libs 263. The `aurora-zlib-ng` and `aurora-262-zlib-ng`
profiles support Arch's zlib-ng-compat 2.3.3-1 with systemd-libs 263
and 262 respectively. Each changes only the expected `libz.so.1` and
its target in that build. Setup checks every desktop file and the
matching instruction index. The other files come from the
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

For a writable test, the Linux reference build used the signed installer’s
4,822,401,024-byte Btrfs filesystem in disposable memory. Preparation added
a regular test account and the missing desktop files while keeping the
installed files under `/usr`. Niri, Quickshell and Foot started. Mg created
a document and Bash edited an existing file and created another in the
account’s home. After unmount, a fresh Linux mount and `btrfs restore`
both read the changes from the existing home subvolume.
`btrfs check --readonly --check-data-csum` passed. The test used software
rendering and a prepared installer, with no access to a physical disk.

The same filesystem listed 1,371 candidate commands and scripts. A separate
build selected 14 of them. Pond launched Mg from the menu, and another
process read its new private document before the desktop closed. A later
session used `cp`, `mv`, `sed` and `grep` on that document. The installed
`sync` command worked with a file, with `-d`, with `-f` and without arguments.
A fresh mount and `btrfs restore` recovered all eight expected files.
With 18 commands prepared from that same filesystem, Bash read the
document in Pond and created a ninth file before launching
`weston-simple-egl`. A second client read that file while the graphics
app was open. After shutdown, the checksum check passed and both readers
found all nine files in the original home subvolume.

With 24 commands prepared, Bash created `~/shift-note.txt`. In Pond,
**Apps** opened **Files (nnn)**, which opened that document in Mg. After
Mg wrote a second line, the original shell and another Linux process
both read the two lines from the same path. Closing the desktop with
Bash still open unmounted the filesystem. A new read-only mount and
`btrfs restore` both found the edited document and the Pond clock
setting. The filesystem and data checksums passed.

The [independent boot check](../tests/aurora_boot.py) used that same
unlinked filesystem as the only block device on an ARM64 QEMU test
machine with 4 KiB logical sectors. It verified the installed Aurora
7.3.0-1-100-ARCH kernel and four modules by SHA-256. The [test init](../tests/aurora_boot.c)
mounted the existing Btrfs subvolumes under the 16 KiB kernel and ran the
installed Bash as the test user. It read both lines, the original home
document and the Pond clock. Bash appended a third line and created
`boot-note.txt`. After a clean unmount, Linxnu read both changes and
appended a fourth line. A separate Aurora boot read the result, checked
ownership and permissions, and left the full filesystem digest unchanged.
This exercises filesystem compatibility across kernels. The test init
starts Bash directly. It does not start systemd or macOS.

In a separate check, Aurora's kernel grew the disposable filesystem to
512 GiB on a sparse device. Linxnu saw the larger capacity and the same
documents and clock. A second process read a new document while the
desktop mount was open. From Files, the installed Nano editor also opened
and changed an existing document. Another process read the new contents
before Nano closed. The device, inode, ownership and permissions stayed
the same. After unmount, Aurora's kernel read both files and confirmed
their contents and ownership. The three Btrfs superblocks at 64 KiB,
64 MiB and 256 GiB agreed, and the offline filesystem and data checksum
check passed.

The [newer signed minimal image](https://github.com/aurora-silicon/alarm-aurora/releases/tag/payload-arch-minimal-52023102833)
matched the `aurora` profile for all 93 desktop files present. A disposable
instance kept those files and added missing desktop files and a test
account. After [Aurora’s first-boot UUID change](https://github.com/aurora-silicon/aurora-platform/blob/62869432ce7f722823cbc60507869020da067a12/libexec/aurora-initrd-root#L684-L766),
the launcher refused the stale root and home entries in `fstab` and
the whole filesystem digest stayed unchanged. The test updated those
entries under Aurora’s own 7.4.0-aurora22 kernel. The Mac launcher never
rewrites them.

The Linux reference build selected 24 commands on that installation.
In Pond, the test changed the clock to 24-hour time, created a document
in Bash, ran the installed Vulkan cube using Mesa lavapipe and edited
the document in Mg through Foot. A second connection saw the edit on
the same inode while the desktop was open. Two independent Aurora boots
under QEMU and an intervening Linxnu session exchanged the edits described
above on that same 4,822,401,024-byte Btrfs filesystem. The final read-only
boot preserved the full digest. The data checksum check passed.

A separate read-only run used [Aurora build 52066624318](https://github.com/aurora-silicon/alarm-aurora/releases/tag/payload-arch-minimal-52066624318).
All 99 graphics inputs present matched the `aurora` profile, including
93 of the 117 ELF files. The minimal installer lacked Niri and Quickshell.
Its Bash 5.3.20 and cat ran against the mounted root. The whole filesystem
digest stayed unchanged. The offline data check passed and the kernel
and four modules matched the 7.4.0-aurora22 pins.

On an Apple silicon runner with `build/root.s` from the `root-data` artifact,
`make mac-aurora-read` downloads the four parts of this installer and checks
their SHA-256 hashes, the complete archive and the extracted root. It wraps
the temporary image in a GPT with 4096-byte sectors and attaches it read-only.
The check compares installed inputs, builds Bash and cat from that filesystem,
executes them through a second read-only claim and compares every byte of the
GPT disk after detach. [The Apple silicon run](https://github.com/plyght/linxnu/actions/runs/52114665428/job/161146999430)
matched 99 desktop inputs, ran Bash 5.3.20 and cat, and released both claims.

Pushes marked `[aurora]` run the [three-runner test](../.github/workflows/check.yml).
Each runner checks the 3.4 GB installer download. On Linux,
`make aurora-prepare` boots Aurora's 16 KiB kernel in QEMU on an anonymous
copy of the verified root. [The test init](../tests/aurora_boot.c) supplies
an unencrypted setup journal on a temporary boot filesystem, runs Aurora’s
installed first-boot program in desktop mode and verifies it finished.
It creates a locked test account and home, writes one document as that
account and unmounts both subvolumes.

On Apple silicon, `make mac-aurora-edit` checks that the original,
unfinished installation still refuses a writable session. It attaches
the completed installation as the second partition of a disposable disk
with 4096-byte sectors. Vim writes the document on that partition. A second
process checks the same inode before Vim closes. After flush, unmount,
detach and reattachment, Bash and cat check the contents, permissions and
identity. The test compares all bytes outside the partition. On Linux,
`make aurora-readback` boots that edited installation read-only and
checks the document again. Both Linux jobs run an offline Btrfs check
including data checksums.

[The test transport](../tests/aurora_blocks.py) passes changed blocks
of the disposable fixture between runners. Each recipient matches the
whole filesystem against the previous job’s digest before mounting it.
Only the test runners need this transfer. The Mac desktop uses the
selected partition in place.

A disposable installation from that build kept the original files and
added missing desktop packages and a test account. Its minimal settings
cache lacked the desktop schemas. Nautilus exited at startup until the
test ran the installed `glib-compile-schemas` under Aurora. Linxnu leaves
the installed settings cache alone.

Aurora's Bash created `notes.txt` on the Btrfs home. The Linux reference
build picked up 24 commands, the installed Pond components and the
account's Niri settings. In Pond, Nautilus opened the file with the
account's chosen GNOME Text Editor. A second process read the changed
line while both windows were open. The same line survived a read-only
remount. Aurora's kernel then booted separately and its Bash read the
edit with the expected owner and permissions. That read-only boot left
the digest of all 4,822,401,024 bytes unchanged. The offline Btrfs check
including data checksums passed.

On Linux, build the test init with `make build/aurora-boot-init` and
use `python3 -B tests/aurora_boot.py --fd N` with an inherited read-only
descriptor from the disposable installer test. It accepts only the
private, unlinked test memfd and expects the four-line result. For the
first boot, `--write-fixture` requires the disposable read/write descriptor,
the initial two lines and no existing boot note. The test has no path
argument for a disk or image. Add `--kernel 7.4.0-aurora22` for the newer
image. Both choices pin the kernel and all four modules by size and SHA-256.

For the GNOME check, use `--gnome` on both boots. With `--write-fixture`,
the installed Bash creates `notes.txt` in the disposable account. The
test refuses to replace an existing entry. After a desktop edit changes
the line from `Afternoon notes` to `notes from pond`, the read-only boot
checks the exact bytes, owner, group, link count and mode 0644. The
Linux test boot uses QEMU with a test init. Mac sessions run without
QEMU.

For the Vim check, use `--vim --kernel 7.4.0-aurora22` on the read-only
boot. The Linux reference changed `installed-note` from `existing home document`
to `edited in Aurora Vim` in the installed editor. A second process saw
the edit while Vim was open. The same inode, owner and mode 0600 survived
remount. Aurora's Bash then read the edit under its own kernel. The
read-only boot preserved the complete image digest and the offline
Btrfs data and metadata checks passed.

To build with `LINXNU_DESKTOP_PACKAGES=aurora-262` from an existing
installation, prepare `build/root.s` on macOS, run `make mac-media-inspect`,
then run `python3 -B loader/media.py --aurora-libs --authorize-read` from
the project directory. Enter the Linux partition UUID locally. This reads
only the three pinned libraries and their aliases under a read-only claim.
The local cache is updated after clean unmount, claim release and a final
partition identity check. No installer image is required for this path.

If you already have the verified installer's regular `root.img` file,
use `make mac-inspect` and
`python3 -B loader/installed.py --aurora-libs path/to/root.img`.
On Linux use `make arm-inspect` and add
`--reader build/ref-inspect --runner qemu-aarch64` to the Python command.
Omit the runner on ARM64. Both paths check the library names, sizes and
pinned digests for libsystemd, libudev and the image viewer's libjpeg
before caching those files in `build/aurora-262/`.
Run the same command again to add libjpeg to an older two-file cache.
Each build directory needs these inputs. A different version stops the
import.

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
account. The file service checks the local passwd record for a unique
regular UID from 1000 to 60000, a nonzero primary GID up to 60000 and a
home directory at `/home/NAME`. It accepts `bash`, `fish`, `zsh`, `sh` and
`dash` under `/usr/bin` or `/bin` as the login shell. The terminal runs
the verified Bash build and leaves the account's shell setting unchanged.
The Linux session drops supplementary groups, uses that UID and GID, and
checks the mount mode on the opened home directory, including a separate
Btrfs home subvolume. A rejected account stops the session. Without
`--user` the read-only session uses UID 0. The writable session always
requires a regular Linux account. The macOS process runs as an unprivileged
user. Selecting a Linux account grants no additional disk access.

For trusted compatible installations only, `python3 -B loader/media.py --desktop`
repeats that check, keeps the same claim and opens an AppKit session. It uses
fullscreen by default. `--window` and `--foot` select a window and the installed
Foot terminal. `--qt-egl` selects the GLES panel build for either the check or
the session. `--pond-sidebar` selects that build with the Pond sidebar.
`--app-egl` selects the GLES command build at launch. Both GLES
builds require their separate targets.

The partition-only build includes the Metal desktop. For the standard
command set, build `make mac-metal-buffers POND_SOURCE=build/pond`.
Add `--metal-buffers` to `--desktop` to require Metal transfers. Before
reading the partition ID, the launcher verifies the local signatures and
checks Metal support in Niri, Quickshell and any selected GLES command
runner. Niri tries a 67 by 5 pixel BGRA image with tightly packed rows.
It uses a [Metal buffer-to-texture copy](https://developer.apple.com/documentation/metal/mtlblitcommandencoder)
and compares all the bytes. During normal display, it uses the same copy
for registered BGRA frames. Niri can queue up to eight imports before
draining the oldest client's queue. When ANGLE accepts the Metal shared
event, Niri checks which imports have finished at presentation. The GPU
waits on the shared event before sampling those textures. Niri can submit
the frame with imports still in flight. It checks completion before
returning each source buffer. For a writable socket with no queued
bytes, Niri can hold up to 4096 bytes of replies per client. The Metal
completion callback releases these in order. Larger replies and messages
carrying file descriptors still wait for the client's imports. The logs
report buffered replies, completion counts, queue depth, capacity drains,
CPU waits and GPU time. A pending import can appear in
more than one check. A failed check stops the launch. The same
installed file checks apply in either mount mode. Programs run as
part of the host user session. Only use software and files you trust.

For outbound TCP, add `--network` to `--pond` for that session. Every
launched command and application then has access to IPv4 and IPv6
destinations reachable by the Mac, including loopback, LAN and VPN
services. Read-only storage does not prevent programs from sending files
over the network. Leave the flag off when working with sensitive files.
Use the full spelling of each permission flag.

With curl installed, request `--require curl` at setup. The desktop
test uses Bash redirection and curl with a temporary certificate for a
loopback HTTPS server. The installed Linux libraries handle TLS. For
ordinary IPv4 and IPv6 hostname lookups, the adapter answers Linux DNS
queries through the Mac's system resolver. This can expose queried names
to the Mac's DNS provider. It leaves the installed resolver and certificate
store unchanged. Listening sockets, general UDP, custom DNS servers and
DNS record types other than A and AAAA are unsupported.

The selected command set can contain just Bash and ordinary utilities.
The compositor and sidebar still use Metal. Include `--require weston-simple-egl`
only to require that particular graphics demo. The `--pond` shortcut selects
`--desktop --selected --pond-sidebar --metal-buffers`.

Pond searches the prepared applications by their labels and command names.
It also indexes words from the installed name, generic name, comment and
keywords. For example, the Arch entry for nnn includes “Explorer”.
During automatic setup and again at launch, Pond checks up to 512
entries under the Linux account’s `~/.local/share/applications` as
well as the system directory. It reads
regular files through directories owned by that account or, for system
entries, by root. It skips symlinks and files writable by other users.
A personal entry replaces a system entry with the same desktop ID.
A hidden replacement suppresses that entry. A short personal name can
appear beside the verified command, such as `Aurora Console (fish)`.
The executable still needs to be in the prepared set. If a new launcher
refers to an unprepared program, repeat setup to include it.

Both `--setup` and `--pond` discover installed apps automatically. To
skip discovery, add `--no-installed-apps` at both steps. Explicit
`--installed-apps` still works. The read-only inspector looks at
up to 512 system launchers under `/usr/share/applications`. It reads
up to 16 KiB per file. Six larger GNOME entries have a 32 KiB limit.
These are Calculator, File Roller, Nautilus, Text Editor, Disk Usage
Analyzer and Clocks.
The inspector reads personal entries as the selected Linux user, then
checks that it restored its original Linux credentials before replying.
It refuses invalid accounts and ambiguous user IDs. Bash and any
`--require` choices come first, followed by eligible personal launchers
and then system launchers. Each group prioritizes graphical commands,
then Foot and terminal apps when available. Remaining slots go to the
usual utilities. Discovery does
not change the program limits or the explicit selection of Vulkan clients.

On the disposable Aurora installation from build 52066624318, setup
selected 64 commands with 246 distinct ELF objects. The live filesystem
check verified all 64. On the read-only mount, `find` located the note
that GNOME Text Editor changed. Bash piped two reads through `tr`,
`sort`, `uniq`, `tee` and `wc`. The result had three distinct words and
all six commands exited successfully.

At launch, Pond reads the entries from the live mount
and matches them against the prepared and verified programs. The file
name can differ from the executable. A same-name entry takes priority
even when it marks a program hidden. Without one, two launchers pointing
to the same command are ambiguous and both are skipped.
The `Exec` field must name the executable directly by basename or full
`/usr/bin` path. A single optional file or URL field code is allowed
and omitted when opening the program. Linxnu always constructs the
command from the verified basename. It never runs the entry as shell
text. Entries that need a particular desktop or working directory are
skipped. `Terminal=true` requires the verified Foot terminal. Built-in
apps and explicit selections take priority within the 32-entry limit.

For ten GNOME [D-Bus launchers](../tools/applications.py), the filename
and complete command must match a known entry. These include Calendar,
Chess, Console, GHex, Loupe, Nautilus, Text Editor, Disk Usage Analyzer,
Clocks and Fonts. For example, the Nautilus entry must specify
`nautilus --new-window %U`. Linxnu starts only the verified executable
without the URL or flags. It skips other D-Bus launchers and arbitrary
arguments. A recognized launcher may still need unavailable services.
The private Wayland session supplies `XDG_SESSION_TYPE=wayland`.
Terminal-only sessions without a display leave that variable unset.

To add an installed program outside the built-in list, use `--require NAME`
at setup. At launch, add `--app NAME` to `--pond` for a standalone program
or `--terminal-app NAME` to open it in Foot. For example, on a test
installation that already has Foot and Lua, use a regular Linux account
in place of `USER`.

```sh
python3 -B loader/media.py --setup --user USER --authorize-read --require foot --require lua
python3 -B loader/media.py --pond --user USER --authorize-read --terminal-app lua
```

The mounted Aurora test also prepared `vim`, `foot` and `cat`. Discovery
found Vim as a terminal app. The installed Vim 9.2 read the GNOME edit
in Ex mode and wrote a temporary file that cat read back on the same
read-only session. In the Linux reference build, launching Vim from Pond
opened Foot. The command `:view notes.txt` displayed the line written by
GNOME Text Editor. Quitting Vim returned focus to Bash on the same desktop.
The loader checks the exact Arch ARM64 Vim 9.2.1571 executable before
adapting its three regex timer functions to a monotonic host timer. It
accepts Vim's specific `/usr/lib/perl5/5.44/core_perl/CORE` search path.
Perl plugins and interactive use of other Vim builds remain unverified.

For Fish and Zsh, include `--require foot --require fish --require zsh
--require cat` at setup. Add `--terminal-app fish --terminal-app zsh`
to the Pond launch. Both open in Foot with the mounted home and the
Linux account’s permissions. The main command window still runs Bash.
The session uses a valid static hostname from the installation when
available. It leaves the Mac’s hostname alone.

On a disposable Aurora installation, the Linux reference opened Fish
4.10.0 and Zsh 5.9.3 from Pond. Zsh loaded its installed line editor.
Fish starts with job control off in this terminal because threaded
processes cannot use the full Linux fork and job control path. On a
read-only mount it starts in private mode with a temporary cache.
On a writable mount it uses the installed home for its history.
Shell startup files and plugins may need more commands or services.

On the same disposable Btrfs volume, setup selected Fish and Foot
from a personal launcher without either being required explicitly.
A second process read the new document and Fish history while the
terminal was open. After unmount, Aurora’s own kernel booted in QEMU.
Its Bash read the document and its Fish found the exact prior command.
The test synchronized the guest clock before querying time-stamped
history. The read-only boot left the filesystem digest unchanged.
An offline check of the filesystem and data checksums passed.

Both launch options are repeatable. Pond lists up to 32 apps in total.
Each name must identify a prepared executable under `/usr/bin`. The
launcher checks the executable and libraries on the mount, and checks
Foot for terminal apps. It refuses an unavailable selection during the
read-only check. The menu accepts no command arguments. An executable
that needs other services, plugins or system calls may still fail after
launch. Use only programs you trust with the selected account and files.

Pond reports early app exits, missing GNOME settings, X11 startup
failures and the limit of eight open apps. It watches the first
30 seconds for startup errors. The sidebar receives the program name
and reason only. An error appears for eight seconds without taking
keyboard focus. Click it to dismiss it sooner.

For a shell script in `/usr/bin`, prepare its name, Foot and any external
commands the script calls. The desktop selector adds the installed
`env` executable for supported `#!/usr/bin/env bash` and
`#!/usr/bin/env sh` scripts. This takes one command slot. Launch with
`--terminal-app NAME` to use Foot. Only verified scripts are listed.
The test runs the Arch Linux `bashbug --version` script with `mkdir`
available. Interactive bug reporting and arbitrary script dependencies
are outside that check.

During discovery, setup checks each graphical launcher's linked
libraries. A dependency on libX11 or libxcb without libwayland-client
selects the X11 path. The first such app needs room for two additional
commands, Xwayland and xkbcomp, unless they were already selected. Pond
checks both helpers again before offering the app. Programs that load a
display library only at runtime may need explicit selection.

The ARM Linux reference ran GNOME Text Editor 51.0 and Nautilus 51.2
using GTK 4.24.2, the private session bus and the installed GSettings
schemas. To request both on a matching test installation, include
`--require gnome-text-editor --require nautilus` at setup. The `arm-gnome-check` and
`mac-gnome-check` targets use the same disposable GTK installation as
the PCManFM test below. The test sets the disposable account's
`text/plain` association to `org.gnome.TextEditor.desktop` and renames
a document in Nautilus. A second Linux process checks that the device
and inode stayed the same. Pressing Enter in Nautilus opens the renamed
file in Text Editor alongside the original window. The test types into
the editor, saves, verifies the contents while both windows are open,
then checks contents, permissions and ownership after a read-only remount.
Setup and launch leave the user's file associations intact.

Aurora's TinySPARQL parser loads `libstemmer.so.0` through a versioned
library link. The runtime accepts this path when the target stays on
the same filesystem, passes the source protection check and matches
the bytes verified during setup. The GTK test installation keeps the
link to `libstemmer.so.0.0.0`. The apps also need their compiled GSettings
schemas. The launcher does not install packages or rebuild system caches.

Setup selects OpenGL ES for qualifying GTK 4 apps by default. It checks
the exact builds of GTK, libepoxy, libwayland-egl and libwayland-client.
Use `--gtk-gl` at setup to require at least one matching app, or
`--gtk-cpu` to keep GTK on software rendering. Neither option is needed
at launch. The [adapter](../loader/gtk_egl.py) routes the supported
libepoxy calls to the Wayland EGL bridge. It requests GLES in the selected app
processes without writing settings to the Linux home. The Mac path
uses ANGLE and Metal. The Linux reference uses Mesa llvmpipe.
The test checks frame releases, transfers and the application renderers.
These checks cannot establish the refresh rate on a physical display.

GTK [uses transparent texture borders](https://github.com/GNOME/gtk/blob/4.24.2/gsk/gpu/gskgldevice.c#L143-L194).
If the [Metal backend](https://github.com/google/angle/blob/c053bf85793bbb83016b1196d04e5df3594b9bcc/src/libANGLE/renderer/metal/DisplayMtl.mm#L963)
lacks that sampler mode, the bridge repeats the outermost pixel.
Images with transparent edges can look different.

Nautilus created its SQLite tag database on the writable test home.
After a clean close, the test checks four tables and the starred-file
schema on a fresh read-only mount. This does not check the whole database.
Other tables require GNOME's own SQLite functions. Search indexing and
network locations still lack services. A read-only home can trigger a
misleading home directory warning.

The [SQLite adapter](hosted.md) supports the verified Arch ARM64 builds
of libsqlite3 and the sqlite3 command from SQLite 3.55.0. On the ARM
Linux test system, the [transaction check](../tests/sqlite_session.py)
started a writer and updated a row from 41 to 42. A second process
read 41 before commit, and a competing writer reported a locked database.
A read-only remount returned 42 and passed SQLite's full integrity check
for this test database. To run the command from Bash, add
`--require sqlite3` at setup and `--app sqlite3` at launch. The
database and its transaction log stay on Linux. Only the temporary index
uses shared host memory. Opening a WAL database can fail when the
filesystem is read-only, when SQLite cannot establish its locks or
when the index exceeds 1 MiB. Do not open another OS's live database.

Setup checks the installed TinySPARQL 3.12.0 parser used by Nautilus
and includes its dependencies in the same verified program. Linux
loads the parser when the application requests it. Two other dependencies
contain data interleaved with executable code. The adapter uses the
assembler's data boundaries from [GnuTLS 3.8.14](https://www.gnupg.org/ftp/gcrypt/gnutls/v3.8/gnutls-3.8.14.tar.xz)
and [leancrypto 1.9.1](https://github.com/smuellerDD/leancrypto/tree/65eb4e7e84e3a5499460a66b1623ccf6c59628b1).
It requires matching file and instruction index hashes before using
those offsets. Other builds go through the normal instruction checks.

The ARM Linux reference test opened L3afpad 0.8.18.1.11 from its installed
desktop entry over GTK 3 and Wayland. It edited an existing document as
the Linux account. On a matching installation, add `--require l3afpad`
at setup and `--app l3afpad` at launch, or use automatic discovery. GDK draws into shared buffers. The first allocation of each
`gdk-wayland` pool fixes its size for the compositor.

GTK 3.24.52 uses GdkPixbuf to load its window controls. Setup recognizes
the verified GTK resource section and both library entry points.
For those builds the adapter reads embedded PNG icons with the installed
libpng. The PNG bytes must lie inside that exact section. When GTK 3 needs
its generic `image-missing` fallback, a private GTK icon theme uses the
bundled PNG at the requested scale. The installed Adwaita theme stays
intact. Explicit SVG requests and other icon names keep their normal
lookup rules. External images may require Glycin and an unsupported
sandbox process. File dialogs, themes and apps that load such images
can still fail.

The optional `make arm-gtk-check` and `make mac-gtk-check` targets take
`INSTALLED_IMAGE` pointing to a disposable ext4 desktop fixture and
`POND_SOURCE=build/pond`. Supply the installed editor, desktop file, GTK
runtime, compiled schemas and MIME database. The test expects the same
`linxnu` account and `notes.txt` as the Xedit test. It checks the edit
through a second connection, checks the filesystem and reopens it
read-only to compare contents, ownership and permissions.

The ARM reference also ran PCManFM 1.4.0 on Wayland. At setup, include
`--require pcmanfm --require l3afpad`. Each PCManFM process has its own
instance socket under the Linux account's runtime path. Two launches can
open separate file managers. A writable home permits changes to existing
files and directories as soon as the Linux application makes them.

For the tested libfm 1.4.1 and [Nautilus 51.2](https://github.com/GNOME/nautilus/blob/51.2/src/nautilus-program-choosing.c#L139-L212)
builds, select one local text document and press Enter. The Linux MIME
database must select `l3afpad.desktop` with `l3afpad %f` or
`org.gnome.TextEditor.desktop` with `gnome-text-editor %U`. Both the
file manager and the editor must be present in Apps as Wayland programs.
The launcher accepts one absolute path up to
1,232 UTF-8 bytes, checks for a regular file and passes the path as one
argument. It starts the editor on the existing Linux session. This avoids
forking a multithreaded GTK process. The Linux mount keeps its noexec
flag. A program-availability query for a prepared command in /usr/bin
can succeed after verifying the file, its dependencies, root ownership,
mode 0755 and write protection. Other program associations, network
locations, desktop services and removable devices remain unverified.

The optional `make arm-file-manager-check` and `make mac-file-manager-check`
targets take the GTK fixture above with PCManFM, libfm and the text
association installed. The test renames the document, checks the device
and inode, opens it in L3afpad, edits it and checks it again after remount.

For audio, prepare `--require aplay` and add `--audio` to `--pond`.
Playback uses a private socket and the Mac’s current output device. The
adapter recognizes one signed Arch ARM64 build of alsa-lib 1.2.16.1.
It supports the default device with blocking, interleaved, signed 16-bit
little-endian stereo samples at 48 kHz. From the Linux shell, play a
compatible recording you own with `aplay recording.wav`. The session
allows four simultaneous players and up to four queued buffers per
player. It has no microphone path, volume control, resampling service,
PulseAudio server or PipeWire session.

The audio checks use silence. The Linux reference checks the PCM bytes
and final drain. It also ran the signed `alsa-utils-aurora` 1.2.16-1
[Aurora package](https://github.com/aurora-silicon/alarm-aurora/releases/tag/testing-20261226.3)
from a disposable ext4 home with the Aurora 262 library profile. That
`aplay` sent 4,096 silent frames and 256 padding frames and closed cleanly.
The Mac check sends the same data to AVAudioEngine’s
offline renderer. Neither test can confirm speaker output or latency
on a physical Mac. The optional `make arm-audio-check` and
`make mac-audio-check` targets use `INSTALLED_IMAGE` and `POND_SOURCE`
with the [signed GTK and ALSA fixture](../tests/gtk_image.py). Only
the test fixture needs the file `/home/linxnu/silence.pcm`.

For a Linux X11 program such as xeyes, pass `--x11-app xeyes` at both
steps. Repeat the option for additional clients. Setup selects the
installed Xwayland server, xkbcomp and the requested programs. Before
writable access, the launcher checks those files and their libraries
on the read-only mount. Keyboard data including the PC geometry must
already be available to xkbcomp.

```sh
python3 -B loader/media.py --setup --user USER --authorize-read --x11-app xeyes
python3 -B loader/media.py --pond --user USER --authorize-read --x11-app xeyes
```

Choosing an X11 app starts an unprivileged Xwayland process and assigns
the app a private display inside the Linux session. All of that app's X
windows share a single Niri window. Closing it disconnects those clients.
The display accepts connections from processes in this session, so only
run trusted programs together. It creates no Mac X11 socket and listens
on no TCP port. This mode uses shared memory for drawing. X11 OpenGL,
window management inside that display and general X11 compatibility
remain unverified.

Xwayland tracks changes in the output scale using `-hidpi`. Individual
X11 applications choose their own font and widget sizes. With
`--clipboard`, Xwayland also shares its X11 selections with the Wayland
session. Apps can exchange text with each other without the Mac shortcuts.
This path needs an Xwayland build with `-clipboard`. The tested Arch ARM64
version is 26.1.0.

For Xterm, `--x11-app xterm` starts interactive Bash without shell startup
files or history on disk. Xterm opens its own terminal as the selected
Linux user. It uses a fixed font and skips login accounting. The Linux
test ran Xterm 414, checked the account and home from Bash, then exited
the shell and closed the private display.

For Xedit, use `--x11-app xedit` at both steps. Move the pointer inside
the editor to give it keyboard focus. Type a path in the filename field
and choose Load. On a writable mount, Save writes the document in Linux.
Xedit can replace the file and retain the previous contents with a
`~` suffix. Use Quit in Xedit before closing the outer window so the
editor can ask about unsaved edits.

Add `--require vkcube` or `--require vulkaninfo` to setup to select those
installed Arch Vulkan tools. Weston's `--require weston-simple-vulkan`
adds **Vulkan triangle** to Apps. With Arch `mesa-utils`, select
`--require vkgears` for **Vulkan gears** or `--require es2gears_wayland`
for **OpenGL ES gears**. Setup requires the selected programs and their
Linux libraries on the mounted filesystem. The Mac build fetches [MoltenVK
1.4.2](https://github.com/KhronosGroup/MoltenVK/releases/tag/v1.4.2) for
Vulkan clients. It verifies the archive, headers and library against
pinned hashes and checks the library signature. A later Metal preflight
rechecks the local files offline. Other selections need no Vulkan downloads.

The two Vulkan tools load `libvulkan.so.1` and resolve
`vkGetInstanceProcAddr`. Weston and vkgears link the library directly.
Setup checks their Wayland and Vulkan dependencies and restricts the
Vulkan entry points they import. The adapter sends calls to the native
library. For graphical clients it creates a headless swapchain and
uses a Vulkan transfer command to write BGRA pixels into the Linux client's
Wayland buffers. The client waits for a fence before presenting.
When vkgears calls `exit` with its device still open, a Linux exit handler
waits for GPU work to finish and releases the transfer buffers. The current
path supports one window and one graphics queue per process. It requires
coherent host memory imports. It does not expose `/dev/dri`, run an
installed GPU driver or establish compatibility with other Vulkan apps.

For the separate test installation, run
`python3 -B loader/vulkan.py --create --pond build/pond` with the desktop
image prerequisites on Linux. Use the generated `build/desktop-roots/vulkan.json`
on the target with the same command minus `--create`. Run
`make mac-vulkan-check POND_SOURCE=build/pond` or
`make arm-vulkan-check POND_SOURCE=build/pond CC=gcc ARM_RUN=` with the
corresponding desktop inputs. The ARM Linux reference needs Vulkan headers
and Mesa's lavapipe driver. These tests use a disposable ext4 image and
replace the selected test commands in the build directory.

The two graphical clients see a private, read-only copy of the project's
Niri, Quickshell and font settings in Linux RAM. The same read-only session
stores verified DejaVu Sans and Mono files and their license under
`/run/fonts`. Both clients verify the font files against their manifests.
The Linux installation can use other fonts. Bash still sees its installed
configuration and fonts. The session uses temporary runtime directories and reads
application files directly from the selected filesystem. There is no
second filesystem to import or merge. The [configuration test](../tests/session_config.py)
uses `make arm-config-variants POND_SOURCE=build/pond` on a Linux development
host with the cached packages, e2fsprogs and btrfs-progs 6.14. It checks a
root missing the project settings and fonts and another with different installed files.

**Experimental read/write mount**

Use only a disposable development installation with a verified backup.
The internal SSD path, system authorization on that hardware, power loss,
forced termination and sleep during writes remain unverified. Leave macOS
boot policy and device permissions unchanged. Linux must have shut down
fully. A hibernation image on another partition cannot be detected here.
Do not run other disk tools or mount the filesystem elsewhere during use.

The partition-only build above already includes the writable service.
On a disposable installation after the read-only checks, use
`python3 -B loader/media.py --pond --user NAME --read-write`.

For the standard command set, build the writable library with `make linux-persistence` followed by
`make build/persistence.s` on Linux. Place that assembly alongside
`build/root.s` and the matching desktop inputs on the Mac. Build
`make mac-workstation mac-media-rw POND_SOURCE=build/pond`. In a foreground
terminal as a regular Mac user, the experimental launch command is
`python3 -B loader/media.py --desktop --user NAME --read-write`.
Enter the partition UUID locally when prompted. The option sets the mount
mode for the entire session. Apps create, edit, rename and remove files
under the selected Linux account's normal access checks. Changes can
reach the partition while programs run. There is no extra save step or
rollback on exit. The session still uses memory for `/tmp`, `/run`,
`/dev`, `/proc` and the graphical settings described above.
In this mode, the Apps menu opens `$HOME/linxnu-note` with the installed
Mg or Nano editor in Foot. Each editor creates the file only when you
write it. Opening it again reads the existing Linux file. Read-only
sessions use `/tmp/note` for scratch work. To include Nano and its
terminal during setup, use `--require nano --require foot`. Add
`--require nnn` to browse existing documents in **Files (nnn)**.

The **Files** button in Pond’s sidebar opens the current Linux home
without installing another app. Click a folder or open a UTF-8 text
document up to 64 KiB. The list skips hidden files, links to other
paths and other users’ files. It stays on the home filesystem. It
shows 24 entries per page and supports up to 4,096 entries per folder
and 32 levels of folders.

On a writable home, Ctrl+N starts a new document and Ctrl+Shift+N
creates a folder. Type the name and press Enter. Ctrl+S writes the
document through Linux on the mounted partition. New files use mode
`0600` and new folders use `0700`. Rename refuses to replace an existing
entry. The editor only replaces regular files owned by the current
user and primary group with one link, mode `0600`, `0640` or `0644`,
plain LF text and no detected extra attributes. It checks for
competing changes, writes and syncs a temporary file in the same
directory, then swaps the names and syncs the directory. Other apps
with the old file open must reopen it to see the new contents.
After an interrupted write, preserve any hidden `.linxnu-*` file
until you have checked both versions. Unsaved typing exists only in
the editor. Closing the entire desktop can discard it.

At launch, Pond reads the account's `~/.config/niri/config.kdl` and
the [Pond configuration](https://github.com/bflycomputer/pond-interface/tree/259c8bdf6525ef02fb39860ad6ade832765e3aad/config/niri)
includes for layout, animation, input and shortcuts under `cfg/`.
It recognizes the [packaged shell link](https://github.com/bflycomputer/pond-pkgbuilds/blob/accc7f8ddb0cd761010243db2f463c0601d8d9a3/pond-interface/pond-shell/PKGBUILD#L68-L80)
to `/usr/share/pond-interface/config/niri/shell` for layout and animation
defaults. Each file is limited to 16 KiB. Home files must belong to the
Linux user and packaged files to root. The reader skips unsafe links,
writable-by-others files and unsupported syntax.

Niri gets a private, temporary configuration with up to 32 named
workspaces, column widths, gaps, borders, focus rings, supported
animations, workspace switching and up to 128 window management shortcuts.
Option acts as Mod. Control+F11, Control+Shift+Space, Option+B, Option+E
and Option+Return stay reserved. While the Bash panel or Files has focus,
Option+B toggles the width of the sidebar unless the screen is already
too small for the full width. Option+E launches Nautilus when listed in
Apps and opens Files otherwise. The Files button always opens Files.
The importer skips startup commands, custom
shaders and launch bindings. It leaves the installed files unchanged.
The bundled layout applies when no supported settings are available.

With `--pond-sidebar`, the sidebar reads the signed-in user's
[theme](https://github.com/bflycomputer/pond-interface/blob/259c8bdf6525ef02fb39860ad6ade832765e3aad/shell/Theme.qml)
and [clock format](https://github.com/bflycomputer/pond-interface/blob/259c8bdf6525ef02fb39860ad6ade832765e3aad/shell/settings/system/DateTime.qml)
from `$HOME/.config/pond-interface/{theme,datetime}.json` at launch.
It defaults to daylight and 12-hour time. On a writable mount, clicking
the clock switch updates the two digits in the existing Linux file
or creates it if needed. The panel checks ownership and refuses links,
unrecognized clock files and changes since its last read. It waits for
Linux to sync and reread the value. On a read-only mount the switch
affects only the running panel. The greeter settings stay unchanged.

With EGL and an expanded sidebar, **Appearance** opens Pond’s
[theme picker](https://github.com/bflycomputer/pond-interface/blob/259c8bdf6525ef02fb39860ad6ade832765e3aad/shell/settings/appearance/Panel.qml).
Choose North, Daylight, Unthemed, Hazel or Wisteria. A read-only session
previews your choice. A writable session uses the Linux account to create
or replace `theme.json` in the same directory. It checks the previous file,
takes a Linux file lock for replacements, syncs the file and directory,
and rereads the setting before switching the panel. An unfamiliar format,
a conflicting lock or an edit since launch stops the change. Other apps
can read this file while Pond is open. The adapter does not run Pond’s
system settings service or change themes in other programs.

At startup, the sidebar also reads `$HOME/.config/pond-interface/wallpaper.json`.
For `"mode": "custom"`, `path` must be an absolute path under the same
Linux home. The panel reads that file through the signed-in account
and sends the picture to Quickshell in memory. It accepts a single,
non-interlaced PNG up to 8 MiB, 8192 pixels per side, 25,165,824 pixels
total and 96 MiB of decompressed scanlines. It drops ancillary metadata
including color profiles. URLs, links, files on other mounts, paths
writable by other users and invalid pictures leave the built-in
background in place. The panel never writes the wallpaper or its settings.

On the disposable Aurora filesystem, the calendar used the installed
Wisteria theme. A separate client read the new 24-hour setting while
the desktop was open. A fresh read-only mount found the same value,
and `btrfs check --readonly --check-data-csum` passed.

The launcher opens only the selected partition with synchronous read/write
access. If the user lacks permission, [authopen](https://keith.github.io/xcode-man-pages/authopen.1.html)
can ask macOS for that specific handle. It uses numeric open flags without
creation, truncation or append. The parent closes its copy immediately
after starting the filesystem service. Other processes receive only their
private file connections. The service checks the selection against IOKit,
claims it through Disk Arbitration, rejects mount requests and tests the
device cache flush before mounting. This coordinates normal clients.
It cannot prevent an unrelated privileged process from writing directly
to the disk.

Linux begins with write requests disabled at the block device. The service
requires a clean, supported ext4 volume with an internal journal or a
single-device Btrfs filesystem with matching superblocks and no pending
log. It checks the Linux root, installed libraries, programs, account and
home while mounted read-only. A failed desktop check closes the session
before write access. The writable path rejects swap entries in fstab,
unrecognized mount layouts, read-only Btrfs subvolumes and pending balance
or device replacement. Boot and EFI partitions stay unopened. A supported
split Aurora installation uses the existing `root` and `home` subvolume IDs
on that same device and Zstd level 1. The Arch pair `@` and `@home` can
omit compression, use `compress=zstd:1` or select Zstd level 3 with
`compress=zstd` or `compress=zstd:3`. Both `fstab` entries must have
the same filesystem UUID and compression level. The reader accepts
one leading slash in the subvolume path and either option order.

For Arch entries generated by `genfstab`, both rows can include `rw`
and any combination of `relatime` or `noatime`, `ssd`, `discard=async`,
`space_cache=v2` and `subvolid=N`. The reader resolves each name on
the selected partition and checks any supplied ID against that subvolume.
It refuses stale IDs, mixed names, duplicate or conflicting options,
and a nonempty directory below the home mount. Linxnu mounts by the
verified IDs, keeps discard disabled and applies the matching compression
level. It never passes the raw options to Linux. The writable path also
refuses Aurora's `/var/lib/aurora/firstboot/pending` marker before it
allows writes. A separate device for home and encrypted volumes remain
unsupported.

Before switching to read/write, Linxnu asks Linux how many blocks the
account can use on the root and home filesystems. It stops if either
reports zero available blocks or a finite inode pool with no entries
left. Free blocks reserved for root do not count. A successful check
cannot reserve space for later edits. An application can still run out
of space or hit a quota during the session.

The [Linux test](../tests/partition_mount.py) changes an existing file
and creates a second file in the mounted home. After unmount,
`btrfs restore` independently reads those files and a third, unchanged
document from the expected subvolume of a disposable test filesystem.
The test also mounts it again read-only to check contents and ownership.

After preflight the service unmounts, switches the Linux block device to
read/write and mounts the same filesystem. It checks the user, home inode
and filesystem IDs again. It never initializes the account, changes home
ownership or gives the desktop Linux root access. Supplementary groups
are dropped. The supported app set still depends on this build.
The block backend bounds requests to the child and checks the live claim.
It uses synchronous writes and handles Linux flush and FUA requests with
`fsync` and `DKIOCSYNCHRONIZECACHE`. After a file or directory change,
the Linux service schedules `syncfs` for two seconds later, including
when no clients send further requests. Another edit does not postpone
the deadline. Busy I/O can delay completion. Applications that need a
durability guarantee should still check their own `fsync` results.

The launcher keeps a private connection to the filesystem service for
the duration of the writable mount. On disconnect, the service stops
taking requests and closes any files still held by other clients.
On normal close and after losing the launcher, Linux calls
`syncfs`, unmounts home and root, and requests a final device flush.
The service closes the device before releasing the claim.

On the disposable Aurora filesystem, an open file edit advanced the
Btrfs generation after 2.08 seconds without another client request.
The test then stopped the launcher abruptly after a second edit and
kept another file connection open. The service disconnected it, unmounted
and exited. A new read-only mount found the second edit and an independent
checksum check passed. The marker still blocked a new writer. This covers
loss of the launcher while the service survives. It does not cover
termination of the filesystem service itself or power loss.

The writable service also handles SIGTERM, SIGINT and SIGHUP directly.
While checking the desktop or waiting for write approval, an interruption
rejects the mount. Once approved, the service stops taking requests,
closes open Linux files and follows the normal sync and unmount sequence.
This can only flush data an application has sent to Linux. On the expanded
Aurora test filesystem, SIGTERM arrived while the new file was still open
and the launcher was connected. The service disconnected the clients and
exited successfully. A fresh read-only mount and Aurora's kernel both read
the new file, and the offline data checksum check passed. SIGKILL and
power loss can bypass this cleanup.

On an unlinked Btrfs test filesystem with separate root and home subvolumes,
the Linux test killed the filesystem process after `fsync` and `syncfs`
returned with the document still open. The next writer refused the mount.
An offline check found no checksum errors and a read-only mount returned
the synced data. That result covers a process killed after a successful
flush. It says nothing about an interrupted write or sudden SSD power loss.

The claim worker listens for [macOS power events](https://developer.apple.com/library/archive/qa/qa1340/_index.html).
Before acknowledging sleep it waits for any current read, write or flush
and pauses new requests. After wake it rechecks the device identity,
mount state and Disk Arbitration claim before resuming. The two-second
watchdog uses awake time. A failed recheck stops I/O. Close the desktop
before putting a development Mac to sleep until this has been tested
on hardware.

Wait for confirmation that Linux unmounted and the claim was released.
An interrupted writable mount may have changed the filesystem. The launcher
leaves an empty file named after the SHA-256 digest of the partition UUID's
16 network-order bytes in `~/Library/Application Support/linxnu/mounts/`.
This status file contains no disk contents. It blocks a second writable
launch under that Mac account until the interrupted session is investigated.
Before approving writes, the launcher syncs the status file, its directory
and the parents of any directories it created. On macOS it also requests
[F_FULLFSYNC](https://keith.github.io/xcode-man-pages/fcntl.2.html#F_FULLFSYNC)
on the file. If any of these requests fail, Linux receives no write approval.
This cannot guarantee recovery after power loss.
If the marker remains, confirm all clients and the service have exited,
then check the unmounted partition offline from a separate Linux system
using `e2fsck -fn` for ext4 or `btrfs check --readonly --check-data-csum`
for Btrfs. Preserve a backup and resolve any reported errors first.
Only remove the corresponding `.active` file after confirming the
filesystem is clean. Never automate a repair or resume a hibernated system
against a modified partition.

`make mac-claims` checks writable device access, geometry, claims and cache
flushes on marked disk images with 512-byte and 4,096-byte sectors.
`make mac-media-rw-check POND_SOURCE=build/pond` uses disposable GPT
attachments. Its split Btrfs volume uses 4 KiB sectors, a Linux data
partition and [Aurora's first-boot UUID change](https://github.com/aurora-silicon/aurora-platform/blob/62869432ce7f722823cbc60507869020da067a12/libexec/aurora-initrd-root#L684-L766).
The installation UUID must match the root and home entries in `fstab`.
The device item keeps the original metadata UUID. All superblock mirrors
must agree, and an unfinished UUID change prevents mounting.
The test rejects the internal build on a virtual device, checks
cancellation before writes, edits files in AppKit and reattaches the device
read-only to verify contents and ownership. It compares every byte outside
the target partition. `make arm-media-rw-check POND_SOURCE=build/pond`
uses unlinked Linux filesystems so independent filesystem tools can inspect
them after shutdown. `make mac-media-selected-check POND_SOURCE=build/pond`
prepares five installed commands from a disposable Btrfs attachment.
It checks the fullscreen Pond sidebar, Bash and an animated GLES client
on Metal, reads both documents and a clock change from another process
while the session is running, then closes the AppKit window with Bash
still open and verifies all three files after reattachment. These tests use no internal disk
or authorization dialog.
