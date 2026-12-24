# Running an ARM64 test program inside a Mac process

**The working compromise is to let XNU schedule physical CPUs.** The Linux Kernel Library (LKL) provides Linux services inside the process. The app exposes no virtual CPU, machine boot environment or privileged guest state. It requires no extension or boot policy changes. The tested code runs with the privileges of the Mac app.

## Where control sits

| Design | Who schedules physical CPUs? | How does Linux run? |
| --- | --- | --- |
| Hosted Mac test | XNU | Ordinary ARM64 application instructions and calls into LKL at EL0 |
| [Cooperative board test](peers.md) | Each side decides whether to surrender a resource | Two trusted EL1 runtimes with one LKL instance each on a simulated board |
| Hardware VM | A host can schedule threads backing virtual CPUs | A hypervisor manages execution of guest CPU state and privileged operations |

A hypervisor can be built into a host kernel. It can also use threads. The relevant question is whether a component supplies and controls the machine interface a guest kernel executes against. A communication protocol by itself does neither. Equal authority is a separate requirement. XNU retains authority on the Mac, including the ability to stop the process. [The reviewed XNU interfaces](xnu-peer.md) do not establish a supported transfer of a physical CPU to another kernel.

## What changes for a system call

The ARM64 [Linux test program](../lab/probe.S) places a Linux call number in x8, issues SVC and checks the result. On the test board our exception handler receives the trap. On a Mac, [XNU handles SVC](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/osfmk/arm64/sleh.c#L940-L946) and [dispatches platform, Mach and Unix calls](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/osfmk/arm64/sleh.c#L2743-L2787). A Linux number in x8 gives no instruction to select LKL.

The [Mac build](../macos/hosted.S) assembles that same source with direct branches at the eleven explicit syscall sites. The [comparison](../tests/hosted.py) checks the entire original 349-byte program body including its literals. It verifies all eleven branch destinations, the link register save and restore, and the resume path at each site and rejects any other difference. The Mac image adds a small entry and return wrapper and the service code. Everything is linked before launch. There is no runtime instruction rewriting.

The [fixture](../macos/fixture.c) checks the order of ten operations. It gets a PID, reads Linux identity, checks a rejected address and an unsupported exec, then opens, writes, seeks, reads, closes and unlinks a file. The final exit returns to the caller. Both builds use the [same bounded file handler](../core/ramfs.c) and Linux ramfs. No Mac file descriptor, mounted volume or disk device is passed in. Run the smoke test in the [README](../README.md) or use the Mac peer test to exercise it twice.

### Why the return address matters

A direct BL writes x30, the return address. Linux leaf functions can put RET immediately after SVC. Blindly substituting BL could make RET jump to itself. In the disassembly of [Debian arm64 busybox-static](https://packages.debian.org/trixie/arm64/busybox-static) version 1:1.37.0-6+b9, 12 of 249 SVC #0 sites are immediately followed by RET. This is a static count from GNU objdump, independent of how many paths run. The original fixed-address Debian BusyBox runs in the board test. The Mac tests use separate shell builds.

The test program now uses that exact leaf pattern for getpid and checks live condition flags, x1 and x17 across it. A branch without link reaches a short routine which saves x30 before calling the shared service, restores it on return and branches to the next instruction. The service preserves x1 through x17 and NZCV. The fixture avoids the Apple platform register x18 and SIMD.

This works for one trusted program with a known stack frame. General programs also need thread-local storage, full register conventions, process creation, signals, memory mappings and often a dynamic loader. LKL and the fixture share one address space. The wrapper provides no isolation from untrusted code. It cannot load arbitrary ELF programs or start Pond.

The Mac shell test extends the same idea to a separate build of BusyBox ash. The original Debian executable uses fixed Linux addresses and stays in the ARM board lab. [The shell recipe](../tools/build-ash.sh) builds BusyBox 1.37.0 from upstream sources with musl 1.2.5 and LLVM compiler-rt 19.1.7 arithmetic routines. It asks the compiler to reserve x18 and produce position-independent code, retains linker metadata, and checks for accidental use of x18. The generated shell assembly travels with those three source archives in the short-lived CI artifact.

[The build adapter](../tools/ash.py) accepts that static shell layout. It resolves addresses for the Darwin linker, routes Linux system calls to ordinary functions and gives the single Linux thread its own thread pointer in data memory. The [entry code](../macos/ash_entry.S) saves the outer application context, switches to a separate stack and restores the caller when ash exits. The Mac never runs the Linux kernel at EL1. There is no runtime code generation or writable executable memory.

[The shell process](../macos/shell.c) provides a guarded 4 MiB stack. [Anonymous memory](../macos/address.c) uses host demand paging. Each single-threaded process can request up to 1 GiB in anonymous mappings, with a separate lazy 256 MiB heap reservation. Unmap, protection changes, limited resizing and reset on exec have [host tests](../tests/address.c). Standard input and output go to the terminal. Flat file names use LKL ramfs, with no host path forwarding. Commands can use shell builtins, redirection and sourced scripts. Threads, child processes, signal delivery, job control, external applications and pipes are unsupported. This is one trusted program in the same address space as LKL. A bug could crash the Mac process. Treat scripts as trusted code.

The [Alpine package adapter](../tools/distro.py) instead starts with existing position-independent `dash`, `busybox` and `ld-musl-aarch64.so.1` executables. It checks the exact versions, ELF layout and relocation types. A Linux build records disassembly offsets that use x18. The converter relocates address references for the Darwin linker and replaces those instructions with calls to short routines that keep the Linux x18 value in private data. Linux syscall sites and thread pointer operations have similar adapters. The code is signed by the standard local build process. No kernel patch, executable memory allocator or VM is used.

The Mac enters the packaged dynamic loader with the program entry and interpreter addresses on the initial stack. The loader finishes its relocations, and the runtime requires read-only protection of both RELRO pages. The simple package tests run one thread in the same address space as LKL. Tests accept only checksum-pinned packages. They never pass in an installation path.

The [Debian adapter](../tools/glibc.py) handles a different interpreter, the packaged glibc and five programs. It rebases those components at build time. The [runtime](../macos/glibc.h) recognizes the expected library open, ELF header, stat and mapping requests, verifies the expected arguments and enforces three read-only RELRO pages. The gap between the two ELF segments is logical. Other host sections can occupy those addresses. This is a test of trusted packages with a known layout.

The [Arch Linux ARM adapter](../loader/plan.py) scans the executable’s interpreter and recursively follows DT_NEEDED. The [catalog](../loader/catalog.py) fixes the expected packages, signing key, libraries and hashes. [Validation](../loader/elf.py) rejects unsupported layouts and dependency names before conversion. The [runtime](../loader/runtime.h) keeps independent mapping and RELRO state for each object until the packaged loader has completed startup. A program that loads arbitrary plugins later would need additional support.

In [session mode](../tests/session.py), a single process runs LKL. A separate tree of host processes runs adapted Linux code. Each process has its own working directory, descriptor table, heap and stack. The [file service](../macos/vfs.c) serializes Linux calls, duplicates shared open file descriptions on fork and uses Linux path resolution. Linux file names never become host paths. Host pipes transfer bytes directly between children. The service does not schedule CPUs, create virtual CPUs or manage a second kernel at EL1.

The [process adapter](../macos/process.c) supports single-threaded fork, wait, a synchronous SIGCHLD notification during sigsuspend, and a bounded exec path. It checks the Linux file against the exact packaged BusyBox executable before reinitializing the linked image, arguments, environment, TLS and mappings. Scripts can also run through the shell. It allows 64 simultaneous client connections and 256 descriptor slots per process. There is no general signal delivery, job control, thread support or arbitrary program loader. The initial process inherits a copy-on-write view of the hosting process. This is not a sandbox.

The [root test](../tests/root.py) uses Alpine’s ARM64 minirootfs release on regular 128 MiB files and sparse 4 GiB and 2 TiB files. The read-only Linux build uses [16 KiB pages](../tools/page-size.py) and reads 4 KiB and 16 KiB ext4 and Btrfs filesystems. The test covers direct filesystems, GPT images and a nested Btrfs subvolume. [Discovery](../lab/root.c) checks the OS identifier, ARM64 shell and interpreter inside each candidate. Two plausible roots, an unreadable candidate or more than 64 Btrfs trees stops the launch. A Btrfs subvolume is remounted by ID and verified again.

The file service switches its Linux root to the selected directory and compares the shell and interpreter with the files used to prepare the native code. Commands read the release’s actual files. The native code is still prepared in advance. Tests compare complete disk digests for the small images and position-dependent digests of all nonzero blocks for sparse images. This test excludes block devices, encryption, multi-device volumes and live partitions. The [image recipes](../tools/roots.py) let the two CI hosts reconstruct identical fixtures from the same verified download.

The [Arch session](../loader/compose.py) stores a single prepared copy of each distinct ELF object and an ordered library list for each executable. The original bytes are present separately for comparison. The [file service](../macos/vfs.c) checks the source executable and each newly needed library in the read-only Linux filesystem. The shell can still start if a different app has changed. On successful exec, the child closes descriptors marked close-on-exec, clears the old mappings, restores the initial data, sets up the new argument stack and enters the packaged interpreter again. Only the active program’s code and data are accepted for syscall buffers.

For the supported glibc fork sequence, the child starts with its own thread ID. A vfork-style call suspends the parent until exec or exit. The child has a private copy-on-write address space. The adapter cannot reproduce programs that deliberately modify the parent’s memory through vfork. Full job control and arbitrary signal handlers remain open.

## Existing approaches worth comparing

[elfuse](https://github.com/sysprog21/elfuse) and [mSL/NABI](https://github.com/mslxnu/native_abi) already use Apple's Hypervisor framework to run Linux programs with syscall translation. [vee](https://github.com/Benehiko/vee) documents a full VM approach with [graphics acceleration on macOS](https://github.com/Benehiko/vee/blob/main/docs/venus-macos.md). These are project descriptions. No independent performance or compatibility measurements were made here.

The question for linxnu is how much existing ARM64 code can run with direct calls into a real Linux implementation, without a virtual CPU. Even a successful answer leaves the desktop, GPU and exclusive filesystem access to prove.

## What would justify more work

Measure a real ARM64 workload with native Linux as the baseline. Test process creation, memory mappings, signals, threads and graphics on disposable data. Validate GPU rendering and frame presentation separately. No current result establishes an advantage over existing software. Before considering a new hypervisor, compare an existing Apple virtualization stack on the same workload and identify a specific measured shortfall that requires changing that layer. File integrity and usable graphics are separate engineering problems in either design.
