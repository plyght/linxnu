# Cooperative resource transfer in linxnu

**Test question.** Can two kernels exchange a running processor and a page of RAM, retain their own state and refuse requests without asking a third scheduler to decide?

The ARM lab gives a narrow reproducible example with two trusted Linux Kernel Library (LKL) instances. XNU does not participate in the lab. The Mac test exercises the same negotiation between native processes under stock XNU. Neither test establishes that XNU can release a Mac core. See the [XNU evidence](xnu-peer.md) and [Aurora evidence](aurora-peer.md).

## What runs where

| Command | Participants | What changes hands |
| --- | --- | --- |
| `make check` | Native threads on Linux or macOS | A logical token and ordinary data. Tests stale generations, saturation, competing decisions, stalls and 10,000 transfers. |
| `make peers` after `make linux` | Two separate ARM64 EL1 images on a three-CPU QEMU virt board | Execution on emulated CPU 2 and access to a reserved 16 KiB page |
| `make mac-peers` with matching generated assembly | Two unprivileged arm64 processes with one LKL instance each | Write access to a shared scratch page via voluntary mprotect calls. XNU schedules both processes. |

### Peers on the simulated board

Each peer has a private copy of Linux, a 128 MiB region, its own 16 KiB stage-1 tables, stacks, exception vectors, cooperative runtime and RAM filesystem. CPU 0 runs peer A's control loop. CPU 1 runs B's. CPU 2 starts in A. The cold reset code runs once at EL3 to select initial entry points, then drops to EL1. The board exposes no EL2, checked by reading ID_AA64PFR0_EL1. There is no resident resource arbiter. [QEMU's secure firmware boot mode](https://github.com/qemu/qemu/blob/v10.0.0/hw/arm/virt.c#L2171-L2187) starts all CPUs without its internal PSCI service. QEMU itself emulates the board on an x86 test runner.

Each kernel creates the same filename with its own private contents. The worker reads the appropriate file using Linux pread64 at each decision, including after refusals. A correct trace starts A A B B A A. The test runner verifies all 129 results against the expected sequence. The two Linux instances are uniprocessor builds. The control CPU enters its Linux instance during startup and shutdown. During normal exchanges only CPU 2 enters Linux. There is no claim of general Linux CPU hotplug or simultaneous SMP execution within an instance.

### Protocol

[core/peer.c](../core/peer.c) is compiled into both participants. A shared, naturally aligned 64-bit value encodes the phase, one side and a 60-bit generation. A compare-and-exchange with acquire/release ordering commits each edge. Only one request can be outstanding per record. Each new request consumes a generation, even if refused. Exhaustion stops new requests instead of wrapping.

| Phase | Permitted action | Next phase |
| --- | --- | --- |
| OWNED | Other peer requests | REQUESTED |
| REQUESTED | Holder declines or agrees | OWNED or DRAINING |
| DRAINING | Donor finishes work, scrubs the page, revokes access and releases | RELEASED |
| RELEASED | Receiver claims after the worker reaches its entry point | ATTACHING |
| ATTACHING | Receiver installs the page and finishes | OWNED |

The holder bit during transfer records the participant responsible for that phase. It is not permission to reuse either resource. The receiving control CPU cannot infer worker arrival from the ticket. The worker must reach the new entry point. A local phase check cannot prove that CPUs or devices have drained. The two implementations enforce those preconditions at the call sites.

In [peer/board.c](../peer/board.c), demand is scripted. Both kernels refuse the first request each time, then accept the retry. The worker verifies and scrubs the complete page, invalidates its entry, broadcasts a TLB invalidation and checks the translation. It crosses a read-only [transition page](../peer/transfer.S) which switches the translation root, invalidates local TLB state and jumps to the other image. That page has no policy, state or return path. The receiver sets its stack and vector base, checks CPU identity, privilege level and mappings, then claims and remaps the page. It verifies all bytes are zero before using the page. CPU 2 and the two anchor CPUs check translation availability. The host test only chooses the fault mode at reset and observes serial output.

The UART, transition page and test mailbox are deliberately shared. No DMA devices, asynchronous interrupts, outstanding device queues, user processes or hibernation are involved. The setup neither saves full live CPU state nor migrates arbitrary workloads. A 16 KiB reserved page is much simpler than hot-removing a block of general RAM.

### Failure boundaries

Separate boots stop the worker after RELEASE and after CLAIM. The anchors observe no progress for at least 10 ms of simulated time, verify absence of the loan translation and independently read their own files. They leave the transfer stuck. Reclaiming a CPU by timeout could let it resume into memory already reused elsewhere. A real implementation needs positive stop evidence and device fencing before recovery.

This is a trusted protocol. An EL1 peer could ignore the rules and change its own mappings or corrupt the mailbox. The lab exercises cooperative behavior and selected fail-stop cases. It provides no security boundary against a bad kernel. The application version has the process protections XNU provides.

### Mac test

Two processes start Linux independently after fork. The current peer declines an initial request, uses Linux uname to write its active page, then accepts a retry, zeroes the page and removes access. The receiving process restores access only after a valid claim. Both verify 128 visits and 128 grants each. These mapping changes use ordinary system calls. No kext, host processor control, privileged I/O, physical RAM hotplug or shared disk is involved. This establishes that the negotiation can run on the Mac while the OS still owns CPU scheduling.

### What would justify a Mac trial

A physical trial requires a documented, reversible interface that lets XNU withdraw a specific core, redirect interrupts and timers, preserve power-management invariants, start the peer and later safely resume XNU. A shared buffer, a kext header or a successful SDK compile is insufficient evidence. No such path was identified in the sources examined. Keep physical storage disconnected from this experiment. No changes to system security settings are justified by these results.
