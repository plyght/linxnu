# linxnu

A research prototype for running Linux cooperatively alongside XNU on Apple silicon. Inspired by [xnulinux](https://github.com/AFK-surf/xnulinux).

**This cannot boot an installed Linux desktop.** The tests leave physical partitions and macOS boot policy untouched.

**[How Linux calls work on macOS](docs/hosted.md)** · **[Peer transfer protocol and test guide](docs/peers.md)** · [Stock XNU constraints](docs/xnu-peer.md) · [Aurora on M5 Pro](docs/aurora-peer.md)

| Experiment | What runs | Evidence |
| --- | --- | --- |
| Mac shell | A separate ARM64 build of BusyBox ash runs as part of a native process. Its Linux file operations use LKL. | [Build adapter](tools/ash.py) and [shell regression](tests/native_shell.py) |
| Read-only storage | A separate build runs the Mac shell in the `etc` directory of a disposable ext4 filesystem. | [Linux storage test](lab/ext4.c) and [shell assertions](tests/ext4.py) |
| Board shell | The ARM board runs an unchanged Debian arm64 BusyBox executable at EL0. The shell can run builtins and source scripts from Linux ramfs. | [Loader](lab/image.c) and [shell tests](tests/terminal.py) |
| Peer CPU and page handoff | Two EL1 images with separate Linux instances exchange an emulated ARM CPU and one 16 KiB page. Both can refuse. The two injected stalls leave the resources unavailable. | [Board tests](tests/peers.py) |
| Native peer protocol | Two Mac processes negotiate use of a shared scratch page while XNU retains scheduling control. | [Mac test](macos/peers.c) |
| ARM64 EL1 lab | A freestanding test host and Linux 6.18 LKL at EL1. A static ARM64 ELF at EL0 calls Linux, checks errors and creates, writes, reads and removes a file in Linux ramfs. | [Boot test](https://github.com/plyght/linxnu/actions/runs/51486928605/job/159112964529) |
| Apple silicon macOS | The same Linux core in a normal arm64 process at EL0, using a native Mach-O build. A build of the ARM64 test program calls into Linux directly, including file operations in ramfs. | [Native call adapter](macos/hosted.S) and [byte comparison](tests/hosted.py) |
| XNU interface | A small call gate compiles for arm64e. A source adapter is tested with substitute thread and register types. No XNU kernel is modified or built. | [Native tests](https://github.com/plyght/linxnu/actions/runs/51486928605/job/159112964835) |
| Display | AppKit fullscreen window, display link, BGRA IOSurface import and Metal blit. Shows a boot transcript or an interactive BusyBox console. | CI checks the shell connection without a screen. On-panel behavior and Linux graphics acceleration remain unverified. |

The Mac path lets XNU schedule normal threads. A separate lab in this repository tests equal authority over transferable resources. Neither uses a custom hypervisor.

The lab uses QEMU **only as an ARM board simulator** on x86, with software CPU emulation and EL2 disabled. In the peer test each image installs its own exception vectors and translation tables. The macOS test uses neither QEMU nor a VM. A supported XNU-to-Linux CPU handoff remains unresolved. There is no general Linux SMP support, process loader, desktop session, physical root, GPU command bridge or load-based resource allocation. No benchmark here estimates M5 performance.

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

For a separate optional check on macOS, run `python3 tools/storage.py`. It asks `diskutil list` for internal physical disks and prints counts of recognized Linux partition types. It omits disk names, identifiers, labels and sizes. The partition type is a hint. It cannot tell us whether Aurora uses ext4, Btrfs or encryption. The check never mounts a volume or reads files from it.

## Test a disposable ext4 filesystem

On Linux with the lab toolchain and e2fsprogs, run `make linux-storage` followed by `make build/storage.s build/sample.ext4 build/ash.s`. This uses a separate LKL tree with ext4 and one Linux RAM disk. The regular kernel tests still use the smaller configuration with block support disabled. The [image generator](tools/ext4.py) uses a new temporary directory, `mke2fs` and a read-only `e2fsck` check. It never mounts a host volume.

On the Apple silicon runner, `make mac-storage` links the generated assembly and the 16 MiB sample into a dedicated test executable. Only use the generated fixture. It accepts no disk path. Linux copies that fixture to its RAM disk, sets block-level read-only mode, checks the flag, and mounts ext4 read-only with journal replay disabled. It verifies a file under `/etc` and all 65,537 bytes of a file under `/usr/lib/linxnu`. The shell reads `os-release`, tries to overwrite it and create another file, then reads it again. Linux unmounts the filesystem and checks the entire RAM disk against the original bytes.

This copy is confined to a test fixture. The intended physical storage path still requires direct, bounded access to an exclusively claimed partition. No device access or mount of the user's installation is implemented. The test does not identify the filesystem, encryption, subvolumes or boot requirements of an installed distribution.

## Source layout

- `core/` implements cooperative fibers, a bounded arena, timer delivery at yield points and a narrow syscall gate.
- `lab/` implements the ARM64 test board, static ELF loader, trusted test program and restricted RAM filesystem calls.
- `macos/` contains the unprivileged ABI test and console display.
- `tools/macho.py` converts the two-section smoke build to assembly for the Darwin linker. Its accepted relocations and section layout are specific to this build.
- `xnu/svc.h` is a development integration boundary. It is not installed, enrolled or wired to a live trap handler.
- `experiments/blood/` contains optional offline tests. The main build has no Blood dependency.

The research code is provided under [GPL-2.0-only](LICENSE). Linux is built separately from the pinned upstream sources. No Apple binaries or proprietary drivers are distributed. Combining XNU and Linux code for distribution would need separate licensing review.
