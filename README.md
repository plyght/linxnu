# linxnu

A research prototype for running Linux cooperatively alongside XNU on Apple silicon. Inspired by [xnulinux](https://github.com/AFK-surf/xnulinux).

**This cannot boot an installed Linux desktop.** The tests leave physical partitions and macOS boot policy untouched.

The [Mac session launcher](tools/launch.py) opens Niri, a Quickshell panel with optional Pond controls and a Bash command window. It takes only the project’s read-only ext4 and Btrfs test images. After preparing the desktop inputs below, build with `make mac-workstation POND_SOURCE=build/pond`. Run `python3 -B tools/launch.py` for fullscreen or add `--window` for a resizable window. Use `--filesystem btrfs-16` for Btrfs. Close the Mac window or type `exit` to stop.

By default the command window sends whole lines to Linux Bash. Up and Down recall commands, Ctrl+L clears the display and Ctrl+U clears the input. Try `niri --version`, `python3.14 -ISB -c 'print(6*7)'` or `seq 1 32 | wc -l`. The build prepares 38 executables, including 30 additional commands discovered on the test installation. The installed Arch script `bashbug --version` also runs through its declared Linux shell.

Use `--foot` to run the installed ARM64 Foot terminal with interactive Bash. It opens its own Wayland window on Niri and a private pseudo-terminal. The [terminal test](tests/foot.py) queries Niri from inside Foot, opens Weston beside it and returns focus to the same shell. A second session ID is valid only while the enrolled terminal child keeps its private connection open. The shell has access to the same Linux mount and desktop services. The nested display paces long input bursts after all keys are released. A bounded Wayland ping and reply sequence lets Niri finish forwarding queued releases before slow rendering triggers accidental repeats.

Add `--terminal` to use interactive Arch Bash with Readline on a private pseudo-terminal. Try `read -r answer` or interrupt `tee` with Ctrl+C. The shell can hand the foreground to a child and reclaim it. The [terminal adapter](tools/pty_bridge.py) handles line editing and a bounded history with `TERM=dumb`. Full-screen terminal apps and suspending jobs with Ctrl+Z are unsupported.

The launcher starts a [private session bus](tools/private_bus.py) using the Arch ARM64 dbus-daemon. Bash can run the installed `dbus-send` and `gdbus` in either command mode. Try `gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus --method org.freedesktop.DBus.ListNames`. The launcher checks that each [command process](tests/command_bus.py) belongs to the shell session before passing its anonymous socket and process ID to the daemon. This requires trusted programs and a shared test identity. There is no system bus, service activation or host socket path. The [integration test](tests/notifications.py) runs gdbus from Bash on the mounted image to send a plain-text notification to Quickshell. Pond displays the newest card, keeps up to eight messages in memory and supports replacement, dismissal and expiry. The test checks the pixels and keyboard focus. The default Quickshell build draws its own content in software.

From Bash, try `niri msg -j windows`, `niri msg action focus-workspace 2`, `wayland-info` or `weston-simple-shm`. Use Mod+1 to return to the first workspace and Mod+Q to close a focused window. The [Wayland test](tests/wayland_commands.py) types the launch command, checks the new window next to Bash, closes it and runs the next command in the original shell. Commands connect to the current Niri instance through private descriptors. Their display and IPC names exist only in the adapter. Graphical programs still need compatible calls and prepared code.

Use `make mac-egl-commands POND_SOURCE=build/pond` with the desktop inputs below and add `--app-egl` to the launcher for `weston-simple-egl`. The [loader](loader/egl_client.py) finds the Wayland EGL and GLES dependencies and adapts the 39 graphics calls imported by this program. On macOS a forked graphics command runs a fresh copy of its host executable before initializing ANGLE and Metal. The Linux arguments, terminal and private file service travel through local descriptors. The [tests](tests/egl_commands.py) check an animated triangle next to Bash and compare submitted buffers with Niri. A second run types `exec weston-simple-egl` in Foot and checks the terminal exits cleanly while Pond and Niri stay live. The ARM Linux test uses Mesa. Other OpenGL clients still require validation.

The launcher passes one locked image to the [Linux filesystem service](macos/vfs.c). Niri, Quickshell and Bash use separate anonymous sockets to access the same mount. Each has a working directory, file descriptors and a creation mask. They share the in-memory contents of `/tmp` and `/run`. Try `echo /tmp/quickshell/by-id/*` to see the live panel's directory. Temporary files disappear when the session ends. The service has no role in CPU scheduling, memory allocation for the applications or display control. This arrangement provides shared files within a trusted session. It does not isolate users or give each program its own Linux kernel process.

**[How Linux calls work on macOS](docs/hosted.md)** · **[Peer transfer protocol and test guide](docs/peers.md)** · [Stock XNU constraints](docs/xnu-peer.md) · [Aurora on M5 Pro](docs/aurora-peer.md)

| Experiment | What runs | Evidence |
| --- | --- | --- |
| Linux packages | The build adapts two Alpine ARM64 shells with musl and five Debian ARM64 programs with glibc. | [Alpine](tests/distro.py) and [Debian](tests/glibc.py) |
| Arch Linux ARM | A dependency scan follows the interpreter and linked libraries of dash, GNU cat, Lua and GNU awk. | [Loader](loader/plan.py) and [tests](tests/loader.py) |
| Linux processes | One BusyBox image supports shell child processes, command pipelines, scripts and shared Linux files. | [Process tests](tests/session.py) |
| Linux threads | Arch glibc starts and joins native host threads through clone3 or clone. | [Thread runtime](threads/runtime.c) and [tests](tests/threads.py) |
| CPU comparison | A freestanding ARM64 ELF and host code run the same integer filter, array blend and Linux process ID query. Native runners report thread CPU times and verify the results. | [Workloads and checks](tests/cpu.c) |
| Arch session | Bash, dash, GNU cat, GNU awk, Lua and threaded Python can share one Linux filesystem and pass data through pipes. | [Assembly plan](loader/compose.py) and [Arch session tests](tests/arch_root.py) |
| Installed programs | A file reader in the Linux library resolves the selected executables, ELF interpreter and dependencies on a read-only filesystem. Build tools prepare a native executable for the selected set. | [Loader](loader/installed.py) and [command tests](tests/installed.py) |
| Desktop programs | Niri checks KDL settings. Quickshell opens a test panel with a clock, screen geometry and an optional upstream Pond control. The full Pond shell still needs additional modules and services. | [Signed package checks](tests/packages.py) and [panel test](tests/quickshell.py) |
| Hosted Niri | The tests check a 1024×768 frame, Ctrl+F11 workspace changes, cursor motion and separate Quickshell and Weston processes. | [Compositor](macos/winit.c), [frame test](tests/winit.py) and [desktop session](tests/desktop_session.py) |
| Desktop graphics on Linux | Arch Niri runs a Weston window. The bridge compares its pixels with Mesa and records focus and workspace changes. | [Nested compositor test](tests/nested.py) |
| Linux libraries and events | A running process can open prepared modules and wait for events from other threads. | [Module tests](tests/modules.py) and [event tests](threads/events_guest.c) |
| Linux root | The Alpine ARM64 release supplies the shell, interpreter, commands and files on a read-only ext4 or Btrfs test image. | [Root discovery](lab/root.c) and [end-to-end tests](tests/root.py) |
| Persistence | Arch Bash saves a document, another client appends to it and a fresh session reads it from ext4 or Btrfs. Only unlinked test images can be written. | [Shared filesystem test](tests/persistence.py) and [block checks](tests/durability.py) |
| Wayland EGL | Packaged ARM64 Weston handles keyboard events and draws with Linux EGL and OpenGL ES calls. | [EGL bridge](wayland/egl.c) and [frame and input tests](tests/wayland_egl.py) |
| Wayland | A packaged ARM64 Weston client connects over a private socket, negotiates xdg-shell and shares buffers with the window. | [Server](wayland/server.c) and [pixel tests](tests/wayland.py) |
| OpenGL ES | A Linux ARM64 module draws offscreen using EGL and GLES. The Mac test targets ANGLE’s Metal backend and checks the pixels against Mesa. | [Rendering](gpu/draw.c) and [comparison](tests/gpu.py) |
| Graphics client | A Linux drawing client responds to input and renders into shared memory. | [Client](graphics/canvas.c) and [frame comparison](tests/canvas.py) |
| Mac shell | A separate ARM64 build of BusyBox ash runs as part of a native process. Its Linux file operations use LKL. | [Build adapter](tools/ash.py) and [shell regression](tests/native_shell.py) |
| Read-only storage | Linux reads ext4 and Btrfs on demand, including a partition inside a GPT image. | [Block driver](linux/volume.c) and [read-only tests](tests/volumes.py) |
| Board shell | The ARM board runs an unchanged Debian arm64 BusyBox executable at EL0. The shell can run builtins and source scripts from Linux ramfs. | [Loader](lab/image.c) and [shell tests](tests/terminal.py) |
| Peer CPU and page handoff | Two EL1 images with separate Linux instances exchange an emulated ARM CPU and one 16 KiB page. Both can refuse. The two injected stalls leave the resources unavailable. | [Board tests](tests/peers.py) |
| Native peer protocol | Two Mac processes negotiate use of a shared scratch page while XNU retains scheduling control. | [Mac test](macos/peers.c) |
| ARM64 EL1 lab | A freestanding test host and Linux 6.18 LKL at EL1. A static ARM64 ELF at EL0 calls Linux, checks errors and creates, writes, reads and removes a file in Linux ramfs. | [Boot test](https://github.com/plyght/linxnu/actions/runs/51486928605/job/159112964529) |
| Apple silicon macOS | The same Linux core in a normal arm64 process at EL0, using a native Mach-O build. A build of the ARM64 test program calls into Linux directly, including file operations in ramfs. | [Native call adapter](macos/hosted.S) and [byte comparison](tests/hosted.py) |
| XNU interface | A small call gate compiles for arm64e. A source adapter is tested with substitute thread and register types. No XNU kernel is modified or built. | [Native tests](https://github.com/plyght/linxnu/actions/runs/51486928605/job/159112964835) |
| Display | AppKit fullscreen window, display link, BGRA IOSurface import and Metal blit. Shows a boot transcript or an interactive BusyBox console. | CI checks the shell connection without a screen. On-panel behavior and Linux graphics acceleration remain unverified. |

The Mac path lets XNU schedule normal threads. A separate lab in this repository tests equal authority over transferable resources. Neither uses a custom hypervisor.

On x86 Linux, the board tests use QEMU software emulation with EL2 disabled. Package and graphics checks can use qemu-user as an ARM64 development reference. In the peer test each image installs its own exception vectors and translation tables. The macOS test uses neither QEMU nor a VM. A supported XNU-to-Linux CPU handoff remains unresolved. There is no general Linux SMP support, process loader, desktop session, physical root, general GPU support or load-based resource allocation. No benchmark here estimates M5 performance.

Read the [feasibility study and engineering plan](docs/architecture.md) for the host, Aurora driver reuse, partition integrity and performance criteria. The [Blood assessment](docs/blood.md) includes a working C comparison and a bounded display buffer test.

## Build the lab

On a Linux development machine with GNU make, Git, a C compiler, AArch64 GCC and binutils, flex, bison, bc, libelf and OpenSSL development headers, Python 3 and qemu-system-aarch64, run

```sh
make linux
make test
make peers
make build/kernel.s
```

The first command fetches the [pinned LKL tree](https://github.com/lkl/linux/tree/276e63de237518350ec16a2773e138a2d1dd3ff2) in vendor/linux. Use a fresh checkout. No system kernel installation occurs. The second command validates the call gate, ELF bounds, thread isolation policy, EL0 file round trip and clean shutdown. The third command starts the three-CPU peer tests. The final command emits Darwin assembly for the unprivileged smoke test. Use the matching assembly with the same source revision. Only build trusted code.

After `make linux`, run `make terminal` for the automated BusyBox shell test or `make shell` to type commands on the simulated board. The first run downloads [Debian arm64 busybox-static](https://packages.debian.org/trixie/arm64/busybox-static) version `1:1.37.0-6+b9` as a test input using curl, ar, tar with xz support and shasum. [The fetch script](tools/busybox.sh) verifies both SHA-256 checksums. The GPL-2.0-only executable stays in the local lab build and is excluded from the Mac assembly.

Wait for the input message. There is no prompt or job control. Try these lines.

```sh
echo 'n=17' > calc
echo 'echo "answer=$((n*3))"' >> calc
. ./calc
exit
```

Expect `answer=51`. The executable runs one shell using its own ARM64 instructions and Linux syscall sites. The [board adapter](lab/terminal.c) manages memory, serial input and exit. The [I/O code](core/stream.c) copies bounded data into Linux and tracks up to 64 descriptors. Use simple filenames in the root directory. Every boot starts with empty scratch storage. External programs, fork, pipes, a dynamic loader, signals and persistent storage are unavailable. Unsupported syscalls return errors. Use only trusted test input. The initial stack has deterministic test bytes for AT_RANDOM.

`make quality terminal` runs the Linux checks after the kernel build. On an Apple silicon runner, `make quality verify-image` checks the Mac code and compares both loaded BusyBox segments against the package in ordinary data memory. Only the simulated board executes that exact Debian file. The Mac smoke test exercises the same redirection code against Linux ramfs. With Blood installed, `make blood-quality` runs the optional language checks.

## Run the Mac experiment

Use Apple silicon, macOS 14 or later, and Xcode command line tools. Put the generated file at `build/kernel.s` in this checkout. It can also be obtained from the short-lived `darwin-assembly` artifact of a successful [workflow run](https://github.com/plyght/linxnu/actions/workflows/check.yml) for the matching revision. In a fresh checkout with GitHub CLI, `gh run download RUN_ID -n darwin-assembly -D build` extracts it. The CI assembly comes from the same build recipe above.

```sh
make check
xcrun clang -arch arm64 -O2 macos/smoke.c build/kernel.s -o build/smoke
./build/smoke
make mac-peers
make mac-display
./build/display
```

For a command line on the Mac, also download `shell-assembly` from the **same** run into `build`, or generate `build/ash.s` with `make build/ash.s` on the Linux build machine. Run the following from the checkout.

```sh
make mac-shell
./build/native-shell
```

Wait for the `linxnu>` prompt. Run the shell example above, ending with `exit`. Piped input runs without a prompt. It has its own empty RAM filesystem on each launch. Only enter trusted commands. The [Mac shell design](docs/hosted.md) uses a purpose-built BusyBox test executable. It cannot run an installed distribution or arbitrary external programs.

With both assembly files in place, run `make try-mac` for the fullscreen shell. It builds the two native executables, tests the shell and its connection to the window, then opens the window. Wait for `linxnu>`. Enter one line at a time.

```sh
echo hello > note
read -r msg < note
echo "$msg $((6*7))"
exit
```

Expect `hello 42`. Press Esc to close. To run again without rebuilding, use `./build/display --shell`. A fresh shell has no `note` file. The window runs a separate copy of the same native shell with pipes for input and output. AppKit draws the text and Metal presents it. This does not test a Linux compositor, GPU rendering by Linux or sustained refresh rate.

The smoke test exits after Linux shuts down. The transcript window opened by `./build/display` remains open for inspection. Press Q or Esc to close. The display requires a Metal device. The Linux message about an unavailable initial console is expected because LKL has no real tty here. This trusted test build has no Linux kernel memory protection. Do not load untrusted code, run with sudo, supply a partition or use the lab image as a boot kernel.

`sh tools/inventory.sh` optionally prints local version, page size and platform information on macOS, or basic filesystem and session information on Linux. It makes no disk changes and sends no data.

The [partition preflight](docs/storage-preflight.md) compares a selected GPT partition UUID against two local metadata scans. It never opens a device. For a separate optional check on macOS, run `python3 tools/storage.py`. It asks `diskutil list` for internal physical disks and prints counts of recognized Linux partition types. It omits disk names, identifiers, labels and sizes. The partition type is a hint. It cannot tell us whether Aurora uses ext4, Btrfs or encryption. The check never mounts a volume or reads files from it.

The separate [partition reader](loader/media.py) uses a read-only child device and a Disk Arbitration claim. After preparing `build/root.s`, build the inventory tool with `make mac-media-inspect`. Its `--inspect` mode resolves ELF dependencies without running any installed programs. After preparing the desktop inputs, `make mac-media-desktop POND_SOURCE=build/pond` builds the file service and runs the [device tests](tests/partition_reader.py) on disposable disk images.

The experimental [desktop file check](docs/storage-preflight.md) compares Bash, Niri and Quickshell with this build. A separate launch mode can start a hosted session only with matching files. Project settings live in memory and the installed filesystem stays read-only. This cannot boot Aurora's kernel, run its system services or save changes back to disk. Access to an internal SSD on a physical Mac remains unverified.

## Test storage on disposable images

On Linux with the lab toolchain, e2fsprogs and btrfs-progs 6.14, run `make linux-storage` followed by `make build/storage.s build/sample.ext4 build/sample.btrfs build/ash.s`. This builds a separate LKL with a synchronous [read-only block driver](linux/volume.c). It lives in the library, with no module installed in the host kernel. Use the matching assembly and the two generated test images on the Apple silicon runner with `make mac-storage`.

The [regular image build](macos/storage.c) accepts an inherited, locked read-only descriptor for a test file. It rejects device paths and raw disks. It checks the filesystem before booting LKL. The [partition parser](core/partition.c) checks both GPT copies and rejects overlapping ranges. The [selection test](tests/selection.py) sends the selected partition UUID, Linux type, disk size, sector size and byte range through a private pipe. The service rejects differences between the record and the image before mounting. Linux requests individual blocks through the driver. There is no full-image load at startup.

[Tests](tests/volumes.py) exercise whole filesystem images and partitions on 512-byte and 4096-byte logical sectors. The 16 MiB ext4 sample uses an internal journal. The 128 MiB single-device Btrfs sample has an `@` subvolume, 4 KiB sectors, 16 KiB nodes and a Zstd-compressed marker. Both mounts disable replay. Tests check nested reads, denied writes and the entire image digest after unmount. Hashing and partition construction happen in the test harness.

For the [Alpine root test](tests/root.py), run `make linux-root` and `make build/root.s root-index root-images` on Linux. On macOS, use `make mac-root` with the resulting assembly, index and image recipes from the `root-data` artifact. Linux uses `make arm-root`. The test selects one Linux root within the virtual filesystem of the library. It never changes the host’s root directory.

The [sparse volume checks](tests/large.py) add large offsets without storing terabytes of zeros. Use `make large-images` on Linux, then `make arm-large` or `make mac-large` in place of the corresponding root test. The Mac checks 4 GiB ext4 and Btrfs files. The ARM Linux job also checks 2 TiB roots, including a partition starting at 3 TiB, both GPT sector sizes and the third Btrfs superblock. The test hashes every nonzero block together with its offset and checks the logical file length. No raw disks are involved.

For the [Arch Linux ARM session](tests/arch_root.py) run `make arch-index arch-images` on Linux. The two runners use `make mac-arch-root` and `make arm-arch-root` with the same kernel assembly and the Arch files from the `program-data` artifact. These regular test files contain selected files from the signed filesystem package, the original link from `/bin/sh` to Bash and the six programs with their libraries. The test checks exit codes, directory changes, inherited variables and a pipeline that adds 50,000 integers. It rejects changes to the shell, interpreter, libraries or apps before running the affected program.

The [reader](macos/inspect.c) uses Linux `openat2` to resolve executable and library paths inside a read-only root. Use only trusted images. With the desktop inputs ready, `make mac-inspect` builds the reader. Run `python3 -B loader/installed.py --list build/desktop-roots/ext4.img` to list eligible regular ARM64 executables and shell scripts in `/usr/bin`. Replace `--list` with `--discover` to follow their dependencies without launching the programs. The reader limits directory entries, file sizes and total code size. The desktop build uses this scan on the small test installation. A full distribution may exceed those limits or contain unsupported libraries.

On a larger trusted image, `python3 -B loader/installed.py --select 12 build/desktop-roots/ext4.img cat sort` checks adaptation of up to 12 commands and scripts. Bash and any named programs are required. It tries `env` next for scripts, then the remaining candidates in alphabetical order. Each inventory entry gets a decision and every exclusion includes a reason. A rejected candidate still uses reader requests and bytes. Add `--prepare` to emit the standalone assembly. This mode requires a disassembler. Selection cannot establish that every syscall or plugin will work at runtime.

The [script tests](tests/scripts.c) cover a limited set of Bash and sh interpreter lines, including `/usr/bin/env bash` when `env` is prepared. Direct execution checks the script and its interpreter against the prepared bundle on the read-only root. The tests require the same exit status through the standard bin aliases and reject a modified script.

To select a smaller set, run `python3 -B loader/installed.py build/desktop-roots/ext4.img bash cat sort wc`. The first program must match `/bin/sh`. For a standalone command set use `make mac-installed INSTALLED_PROGRAMS="bash cat sort wc"`. ARM Linux uses `arm-installed`. The build reads only the requested ELF files and dependencies and emits a local adapter. Linux file operations go back to the mounted image. The test rejects a changed executable or an unprepared command. This checks file identity. It cannot make untrusted code safe. ELF layouts, plugins, supported syscalls and program startup behavior still limit compatibility.

The optional [attachment tests](tests/attached.py) use `hdiutil` to attach a generated GPT image read-only without mounting it. They require an unprivileged user with permission to read that attachment. `make mac-attached POND_SOURCE=build/pond` compares every read with a separately generated, locked reference because hdiutil holds the backing file open. `make mac-direct POND_SOURCE=build/pond` uses only the two read-only device descriptors for the Linux session. It validates the parent's marker, both GPT copies, the registry relationship and the child geometry. Only the child supplies filesystem data. `make mac-direct-desktop POND_SOURCE=build/pond` starts Niri, Quickshell and Bash on that mount, checks the Metal drawable and uses keyboard input to test a Linux configuration path. It uses ext4 for the window and Btrfs for fullscreen. Both paths require a marked virtual disk and check that the test image is unchanged after detaching.

`make mac-claims` tests Disk Arbitration claim contention and release on a separate disposable image. Only this test asks Disk Arbitration for an already claimed partition. It requires a successful claim callback, rejects dissent and checks the identity of the marked blank partition again. The [daemon can time out a previous holder](https://github.com/apple-oss-distributions/DiskArbitration/blob/a542bda934211dc3c301bfdcc7f21349c4164a85/diskarbitrationd/DAQueue.c#L154-L249), so a grant cannot prove voluntary release. The two test sessions must demonstrate an explicit busy response followed by a successful handoff. The test never forces a detach or requests a mount. Claims cannot exclude all readers and writers. The normal launcher still requires regular files and cannot open a physical installation.

The write test uses a separate build. On Linux run `make linux-durability` then `make build/durability.s`. With this assembly, the distro index and fixtures in `build`, run `make mac-durability` on Apple silicon. [The harness](tests/durability.py) creates a temporary file, unlinks it, then passes its descriptor to two successive Linux sessions. It verifies a shell append and a 65,537-byte binary file after unmount, checks that the source is unchanged and runs external filesystem checks where installed. The regular build has no write callback. The test build rejects linked files, device nodes, partitions and unexpected layouts.

For the [desktop write test](tests/persistence.py), prepare the desktop inputs, run `make linux-persistence` and then `make build/persistence.s` on Linux. Use `make mac-persistence POND_SOURCE=build/pond` or `make arm-persistence POND_SOURCE=build/pond` with this extra assembly. A dedicated 16 KiB kernel discovers a root read-only, checks the selected subvolume again on a writable mount, then runs the shared file service. Only the harness passes a private, unlinked, locked regular file. The test checks the saved document from another process after sync and unmount. The file in `/tmp` must disappear. The normal launcher always uses read-only assembly.

These are trusted, generated inputs. Filesystem checks are intentionally narrow. Device ownership, encryption, other subvolume layouts, physical writes and crash recovery on a real Mac are unresolved. The advisory file lock is sufficient only for the cooperating test processes.

## Test released programs and frame presentation

For the [CPU check](tests/cpu.c), run `make cpu-image` with the Linux toolchain and use the resulting assembly with `make mac-cpu` or `make arm-cpu`. The hosted and direct paths use the same adapted machine code. A separately compiled host function is a second comparison. The system call case compares a call through the adapter with a direct call to LKL. QEMU checks results only. Runner timings cannot predict sustained throughput, responsiveness or power use on a physical Mac.

On Linux with the cross toolchain and qemu-user, run `make distro-index canvas`. The first target downloads specific ARM64 packages from Alpine 3.22 and indexes the instructions that use register x18. It checks both package and executable hashes. Only the offsets are passed to the Mac job. The second target builds the [ARM64 drawing client](graphics/canvas.c), runs its ELF with Linux input events and a shared buffer, and records hashes of 20 frames. CI sends the adapted client assembly and reference hashes to the Mac.

With the corresponding artifacts in `build`, `make mac-distro-storage` fetches those same Alpine packages, adapts their machine code at build time, and tests both dash and BusyBox on ramfs and the read-only filesystems. These are the released executables and their own musl loader as input. The adapter changes ELF addresses, calls, thread-pointer access and use of Apple's reserved register. It rejects other packages. This is a compatibility test for trusted code. See [how the adapter works](docs/hosted.md).

`make glibc-index` on Linux prepares a second index for the Debian packages. The Mac job uses `make mac-glibc` to test their loader, `true`, `cat`, `echo`, `uname` and `dash`. Only the prelinked libc mapping sequence for those packages is implemented.

`make arch-index` on Linux scans the signed Arch Linux ARM packages with GNU objdump. `make mac-arch` and `make arm-arch` use the same index and pinned packages. Both hosts need GnuPG and Python with XZ support. [These tests](tests/loader.py) exercise up to eight ELF objects together, including glibc, libm, libedit, ncurses, GMP and MPFR across the four programs. A package update requires new pins and a new index.

For desktop command tests, run `make desktop-reference desktop-index` on Linux with AArch64 binutils, GnuPG, XZ support and qemu-user. The [manifest](loader/desktop_packages.json) pins 117 files from 78 signed packages. Linux checks every package and compares the disassembly with the original instructions. Use `make arm-desktop` or `make mac-desktop` with the same index, signed packages and kernel assembly. The [desktop root tests](tests/desktop_root.py) also need `make desktop-images` on Linux, the Arch index and the read-only 16 KiB Linux build. The corresponding targets are `arm-desktop-root` and `mac-desktop-root`. They check both programs in one Bash session on disposable ext4 and Btrfs filesystems. Run the workflow manually or include `[desktop]` in a commit message to include these larger tests.

With the desktop and Wayland indexes, compiled US XKB map, Weston reference hashes and kernel assembly in `build`, run `make mac-winit` on Apple silicon or `make -o build/kernel.s arm-winit CC=gcc ARM_RUN=` on ARM Linux with Mesa. Each build verifies the fonts, keyboard data and Wayland libraries. Niri uses its nested Wayland backend. One test uses Niri’s event stream to check the workspace switch. A second connects a separate adapted Alpine Weston process through a private socket pair. It checks window focus, changes in the rendered pixels, buffer release and clean shutdown. These tests use Linux RAM for the configuration and assets. There is no login service, system D-Bus or physical display in these checks.

The [graphical root checks](tests/winit_root.py) use `make mac-winit-root` or `make arm-winit-root` with the desktop root inputs. Each test passes an open read-only regular file to Niri. Linux mounts ext4 or Btrfs, checks 97 files against the build inputs and runs the adapted compositor with the configuration, fonts and keyboard data from that filesystem. Its temporary directory is a private RAM filesystem. The checks exercise a workspace switch, verify that the image stays unchanged and reject a modified Niri executable. The root session also verifies the Qt module list and reads Quickshell's QML, plugins, fonts and locale from that same image. The standalone Weston test uses RAM. Bash can also launch the installed shared-memory client from the desktop root. Physical disks and arbitrary installations are unsupported.

For Pond controls, run `python3 -B loader/pond.py --fetch` on both build machines. Generate the recipes with `make desktop-images POND_SOURCE=build/pond` on Linux and exercise them with `make mac-root-session POND_SOURCE=build/pond` on the Mac. ARM Linux uses `arm-root-session`. The [Pond input list](loader/pond.py) pins the upstream [controls, calendar and themes](https://github.com/bflycomputer/pond-interface/tree/259c8bdf6525ef02fb39860ad6ade832765e3aad/shell), verifies the license and omits the restricted font. Click the switch to change the clock format or the date to open the calendar. The [calendar test](tests/pond_calendar.py) advances a month, returns to today and closes the overlay with Escape. The adapter uses the original date grid and date calculations, positions the overlay under the top bar and uses font glyphs and a Qt gradient for navigation and styling. Without `POND_SOURCE`, the build uses the basic panel.

The [overlay test](tests/qt_egl.py) runs the Pond panel, a calendar and a live notification above Bash. It requires a replacement over D-Bus while the calendar is open and checks that the same terminal regains focus. Run `make mac-quickshell-egl-overlays POND_SOURCE=build/pond` or use `arm-quickshell-egl-overlays` on ARM Linux. The test compares the bytes sent by each Qt window with the buffers imported by Niri.

The optional [Qt EGL test](tests/qt_egl.py) runs the Pond panel using Qt Quick on OpenGL ES 3 with Mesa on Linux or ANGLE on Metal. Use `make arm-quickshell-egl POND_SOURCE=build/pond` or `make mac-quickshell-egl POND_SOURCE=build/pond`. It verifies the renderer, clock, switch, calendar and frame releases. Use `arm-quickshell-egl-root` or `mac-quickshell-egl-root` with the same Pond source to check Bash and the panel together on the same read-only mount. With the Mac workstation and EGL root targets built, add `--qt-egl` to the launcher to use this renderer. The test counts submitted, released and acknowledged buffers. It does not measure physical display refresh.

For an opt-in Metal path, build `make mac-metal-buffers POND_SOURCE=build/pond` and launch with `python3 -B tools/launch.py --metal-buffers`. This selects the EGL builds of both Quickshell and installed graphics commands. The launcher checks the local signatures and asks all three graphics programs to initialize ANGLE on a Metal device with shared events. It stops on missing support. For complete registered BGRA frames, Metal writes the client image into shared memory and imports a snapshot for Niri. This still moves pixels on the GPU. A client can start its next frame before the previous display callback. It must finish the export before handing the buffer to Niri, and Niri must finish reading it before release. Other programs using ordinary Wayland shared memory can still draw on the CPU.

The [combined graphics test](tests/metal_desktop.py) checks the animated app beside the panel and Bash, then runs the fullscreen launcher. It compares frame completions, buffer totals and byte counts across both clients and Niri. The transfer path skips CPU readbacks, while the tests still sample final pixels. The separate verification targets keep their CPU comparisons. On ARM Linux, `make arm-combined-egl POND_SOURCE=build/pond` runs the same headless exercise and callback scheduling with Mesa.

The [window tests](tests/window.py) check resize events in Niri IPC and Wayland. The build verifies three instructions that set the nested backend to 60 Hz and adapts them to read a startup value. Headless runs can request `--refresh-hz 60` or `--refresh-hz 120`. The Mac window uses its screen maximum up to 120 Hz and requests callbacks through a display link. Moving to another screen updates the display link, while the reported Niri mode stays fixed until relaunch. A reported mode does not establish physical refresh, sustained frame rate or variable refresh support.

AppKit sends changes in backing scale to Niri over the private session socket. The [scale test](tests/desktop_scale.py) switches between 2× and 1×, checks the panel pixels, and types into the same Bash session at both sizes. It runs on a fixed 1024×768 output. Measuring a physical Retina display requires a separate hardware test.

For local timing, run `LINXNU_PACING=1 python3 -B tools/launch.py --fullscreen`. This keeps the display link active while idle, which can increase power use. On exit it reports display link intervals, intervals between Linux frame handoffs and elapsed time from handoff to command encoding, completion and presentation. It reports the GPU duration of the final Metal pass when the device supplies timestamps. A GPU command can complete even when macOS supplies no presentation timestamp. Each history holds the latest 512 samples. A changed frame means a newer drawable was presented between samples. A held frame means the same drawable was most recent at both timestamps. Missing evidence counts as unknown. The measurements exclude input processing before handoff and cannot confirm physical panel scanout or changes to individual pixels.

Run `make mac-egl-session POND_SOURCE=build/pond` or `make arm-egl-session POND_SOURCE=build/pond` to open the packaged Weston OpenGL ES client beside the Quickshell panel. The [test](tests/desktop_session.py) checks animation and sends F11 twice through Niri to the focused client. It checks the negotiated sizes against the drawn pixels and exits Weston with Escape. Each process renders through EGL. On Linux the bridge can read BGRA pixels directly into Wayland shared memory when the renderer supports the format and row order. On macOS, `make mac-egl-transfer POND_SOURCE=build/pond` compares the CPU copy with a Metal compute pass that writes directly into page-aligned Wayland buffers. The first Metal transfer to each buffer is verified against the IOSurface. The test tags the Weston buffers and asks Niri to create independent Metal textures from complete, tightly packed frames. The [transfer check](tests/metal_transfer.py) compares frame counts and byte totals with the producer and checks the first snapshot of each pool. This path still copies bytes on the GPU and synchronizes the snapshot before returning the original buffer.

The [Metal check](macos/desktop.m) records command completions separately from drawable presentation timestamps. The presentation interval check skips if no consecutive drawable timestamps are available. The [workspace test](tests/pond_workspace.py) uses the pinned Pond card and an adaptation of its Niri event model to track focus and occupied workspaces. Click a workspace number to focus it. Pond reads Niri events on one private connection and sends workspace actions on a second one. The test compares the active workspace number and the rendered indicator after each click. Screenshot actions and process launches remain outside this adapter. The [focus test](tests/egl_commands.py) queues a complete Bash command while the Qt client is paused across a window close and two workspace changes on Linux. The loader checks the pinned Qt Wayland activation code before arranging for Qt to apply its own focus update ahead of the next key. The [command test](tests/desktop_commands.py) sends keys through Niri and compares the pixels of the resulting Linux output with reference lines in the same window.

The display accepts fixed-size shared buffers allocated for that connection. A descriptor can be imported once. The tests reject reused handles and handles from other connections. Linux seals the backing files against size changes. On macOS they are unlinked files shared with a trusted client. Linux tracks the compositor’s SIGBUS disposition in LKL. A hardware fault in the host process still ends the test. These programs are for trusted, pinned packages only.

Run `make mac-desktop-session` or `make -o build/kernel.s arm-desktop-session CC=gcc ARM_RUN=` with the same inputs and the Linux library built with file locking. The [session controller](tools/session.py) connects each application to a private Wayland stream. Niri shares a keyboard map with Quickshell and receives its panel buffers. The test checks the layer and clock, opens Weston beneath the panel, closes each app through its own protocol and compares the restored desktop with the initial frame. The Qt client runs QML through the interpreter and paints in software. Niri uses OpenGL ES for composition, through ANGLE on Metal on macOS. The pinned Arch Quickshell package warns that it was built with Qt 6.12.0 while the current libraries use 6.12.1.

On ARM Linux, `make arm-nested CC=gcc ARM_RUN=` launches Niri in a private Wayland display. It tests Mesa, shared memory and the direct EGL queue, with a workspace change and a separate run showing an animated Weston window. The [workflow](.github/workflows/check.yml) lists the required Mesa, font and keyboard packages. This test uses the Linux kernel on the runner. It does not demonstrate the hosted compositor on macOS.

`make module-index` on Linux checks the original Arch Lua program with two signed plugins, then an event loop test with Arch glibc. The matching `arm-modules` and `mac-modules` targets need the Arch and module indexes, the event assembly fragments and the kernel assembly. They exercise the same programs through the adapter.

`make thread-fixture` builds a Linux [pthread test](threads/guest.c) and checks it with the original Arch glibc. CI passes assembly fragments for that test to the two ARM runners. With the matching Arch index, `make arm-threads` and `make mac-threads` check independent thread-local state, register preservation, wait queues, timeouts, wakeups, joins and process exit with a blocked thread. The [Arch root test](tests/thread_root.py) uses the same thread support inside a shell with mounted filesystems. It also tests changing programs after the last worker has joined.

`make mac-session` tests the separate process runtime on Apple silicon with the Alpine index, kernel and storage assembly, and sample filesystems. To run a pipeline manually after that test, use `printf 'seq 1 50000 | grep 7 | wc -l\n' | build/session`. Expect `17195`. This program supports only the trusted BusyBox image, its applets and compatible shell scripts. It has no host filesystem path passthrough. The test checks shared file offsets, directory changes, child exit status, background wait and pipelines. See the [process implementation](macos/process.c) and [filesystem service](macos/vfs.c).

`make mac-canvas` runs the graphics client in an ARM64 Mac process. The Linux client uses the CPU for drawing. On the Mac it writes directly into a shared IOSurface. The test checks the pixels against every Linux reference frame. It also checks Metal texture transfer when the runner provides a Metal device. `./build/canvas-window --canvas` opens the interactive version. Drag to draw, use 1 through 5 for colors, square brackets for brush size, Z to undo, C to clear and Esc to close. The test covers neither Linux GPU rendering nor a complete Wayland compositor.

`make wayland` on Linux checks the private Wayland server, runs the original ARM64 Alpine `weston-simple-shm` with libwayland-client, libffi and musl, and records three frame hashes. With the matching kernel assembly, Wayland index and hashes, run `make mac-wayland` on Apple silicon to compare the adapted client against that reference. The Mac reads the IOSurface and checks a Metal copy if a device is available. Run `build/wayland-window` for fullscreen display. Press Q or Esc to close. This handles a single CPU-rendered xdg-shell client.

`make gpu-linux` runs a [GLES program](gpu/draw.c) on ARM64 Linux with Mesa. The build checks every import and the original instruction bytes, then compares the rebound code against Mesa and an independent pixel calculation. `make gpu-mac` uses the resulting assembly and pixel hashes. It verifies the pinned ANGLE frameworks and their Apple Developer ID signatures. The build signs separate local copies as standalone libraries, binds the same program to EGL and GLES, and requests hardware Metal rendering to an IOSurface. A machine without a Metal device reports a skip. This test runs offscreen, separately from the Wayland window.

`make egl-index` prepares a separate Alpine ARM64 `weston-simple-egl` test. `make egl-reference` records moving bars and a shaded triangle from stock Debian ARM64 Weston of the same version with Mesa. The [Mac test](tests/wayland_egl.py) uses `make mac-egl` with those artifacts and the kernel assembly. Linux uses `make arm-egl`. The compositor delivers F11 twice and Escape over Wayland. The checks require matching fullscreen requests, changing alpha and a clean exit. Three moving-bar frames must match exactly. Triangle channels have a tolerance of two levels out of 255.

Run `build/egl-window` for the full-screen EGL experiment after the Mac test. Press F or F11 to toggle the client’s fullscreen state, Escape to exit Weston or Q to close the host. By default the window uses two IOSurfaces for direct Metal presentation. The shared-memory path remains available in the reference tests. Use `--stats` to print local presentation measurements. A hosted runner cannot establish physical ProMotion timing.

The Linux cross-check can also run locally after producing the kernel, storage and durability assembly, fixtures, package indexes and Wayland frame hashes. Use `make arm-programs` on an x86 Linux development host with the AArch64 cross compiler, static libc and qemu-user. CI uses an ARM Linux runner with `ARM_RUN= CC=gcc` to test without emulation. Its offline checks use `e2fsck` and `btrfs check` on the unlinked temporary files.

## Source layout

- `core/` implements cooperative fibers, a bounded arena, timer delivery at yield points and a narrow syscall gate.
- `lab/` implements the ARM64 test board, static ELF loader, trusted test program and restricted RAM filesystem calls.
- `macos/` contains the unprivileged ABI test and console display.
- `tools/macho.py` converts the two-section smoke build to assembly for the Darwin linker. Its accepted relocations and section layout are specific to this build.
- `xnu/svc.h` is a development integration boundary. It is not installed, enrolled or wired to a live trap handler.
- `experiments/blood/` contains optional offline tests. The main build has no Blood dependency.

The research code is provided under [GPL-2.0-only](LICENSE). Linux is built separately from the pinned upstream sources. No Apple binaries or proprietary drivers are distributed. Combining XNU and Linux code for distribution would need separate licensing review.
