# Can stock XNU hand a core to Linux?

**No supported handoff was found in the reviewed interfaces.** The decisive test is whether XNU can stop scheduling a specific core, drain its work and interrupts, let another kernel start there with its own mappings, and safely accept it back. A mailbox only carries the request. Even a successful CPU offline operation would leave the restart path to solve.

This is a source audit of Apple's [xnu-12377.121.6](https://github.com/apple-oss-distributions/xnu/tree/ac9718fb1af618d5ce8678d0dc6e8a58f252216f), the newest tag returned by [Apple's published tag list](https://github.com/apple-oss-distributions/xnu/tags) at review. A particular shipping kernel, SDK and board firmware can differ.

## What the names actually do

| Candidate | Evidence in this source release |
| --- | --- |
| Mach processor requests from an app | [The start and exit requests](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/osfmk/mach/processor.defs#L82-L117) take a processor port. Neither accepts a peer entry point. [The scheduler](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/osfmk/kern/sched_prim.c#L7390-L7462) can refuse offlining for system or power policy reasons. [Processor control](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/osfmk/kern/processor.c#L1427-L1437) delegates to [an ARM stub that returns failure](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/osfmk/arm/cpu_common.c#L92-L99). |
| Kext processor requests | [Unsupported exports](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/config/Unsupported.exports#L161-L163) alias both operations to kext-specific functions. [Exit](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/osfmk/kern/processor.c#L1197-L1210) and [start](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/osfmk/kern/processor.c#L1260-L1274) each return `KERN_FAILURE`. |
| IOKit CPU start and halt | **Do not call these as probes.** The [export map](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/config/IOKit.exports#L133-L137) redirects start to `PE_cpu_start_from_kext`. [That function and `PE_cpu_halt` both panic unconditionally](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/iokit/Kernel/IOCPU.cpp#L90-L116). [XNU itself uses a different internal entry](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/osfmk/arm64/cpu.c#L924-L969) with its own thread state. |
| XNU kernel worker | [Mach exports](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/config/Mach.exports#L23) include `kernel_thread_start`. A scheduled XNU thread gives the hosted model a place to run. XNU retains scheduling authority. |

## Buffer sharing and RAM transfer

[IOBufferMemoryDescriptor](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/iokit/IOKit/IOBufferMemoryDescriptor.h#L195-L217) supports wired buffers and kernel/client mappings. The descriptor controls the allocation's lifetime. That is useful for a mailbox. It does not establish that Linux may adopt those pages into its own physical allocator, change mappings independently, or return them after a crash. The [SPTM pmap implementation](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/osfmk/arm64/sptm/pmap/pmap.c#L4370-L4388) coordinates root changes with the system monitor on builds using that path. A lab result with ordinary ARM page tables cannot establish compatibility with that implementation.

## Recheck without changing a Mac

Run `sh tools/xnu-audit.sh` on a macOS runner, or pass an existing SDK directory as the sole argument. It reports selected header text, including any unavailable headers. A match says nothing about whether the symbol is callable, supported or functional. A missing header only limits the scan. No processor operation or extension load occurs.

Apple documents [arm64e and restart requirements](https://developer.apple.com/documentation/systemextensions/implementing-drivers-system-extensions-and-kexts) and [the security policy for third-party kernel extensions](https://support.apple.com/guide/security/sec8e454101b/web). Changing those settings would not supply the missing lifecycle API. Keep the Mac on its current policy. Before a hardware trial, require evidence of a supported, reversible handoff that covers [timer and interrupt migration](https://github.com/apple-oss-distributions/xnu/blob/xnu-12377.121.6/osfmk/arm64/machine_routines.c#L818-L872), power coordination, mapping lifetime and safe failure recovery.
