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

The [Mac build](../macos/hosted.S) assembles that same source with direct branch-and-link calls at the eleven explicit syscall sites. The [comparison](../tests/hosted.py) checks the entire original 309-byte program body including its literals. It verifies all eleven branch destinations and rejects any other difference. The Mac image adds a small entry and return wrapper and the service code. Everything is linked before launch. There is no runtime instruction rewriting.

The [fixture](../macos/fixture.c) checks the order of ten operations. It gets a PID, reads Linux identity, checks a rejected address and an unsupported exec, then opens, writes, seeks, reads, closes and unlinks a file. The final exit returns to the caller. Both builds use the [same bounded file handler](../core/ramfs.c) and Linux ramfs. No Mac file descriptor, mounted volume or disk device is passed in. Run the smoke test in the [README](../README.md) or use the Mac peer test to exercise it twice.

This works for one trusted program with known registers and a fixed stack frame. BL changes the link register. A general program can depend on the original link register, flags and other registers, have its own dynamic loader or make inline system calls. LKL and the fixture share one address space. The wrapper provides no isolation from untrusted code. It cannot load arbitrary ELF programs or start Pond.

## What would justify more work

Measure a real ARM64 workload with native Linux as the baseline. Test process creation, memory mappings, signals, threads and graphics on disposable data. Validate GPU rendering and frame presentation separately. No current result establishes an advantage over existing software. Before considering a new hypervisor, compare an existing Apple virtualization stack on the same workload and identify a specific measured shortfall that requires changing that layer. File integrity and usable graphics are separate engineering problems in either design.
