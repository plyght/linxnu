# Blood for linxnu

**Use Blood for optional offline tests. Keep the EL1 code in C and assembly.**
The [display buffer model](../experiments/blood/buffers.blood) checks a proposed
reuse protocol. It explores all 1,679,616 eight-event sequences over acquisition,
publication, dropping a pending frame, submission, completion and stale completion.
A GPU-owned slot must remain unavailable until the matching serial returns.
Both Blood tests passed in the cloud. This is bounded exploration of a model.
The current Mac display creates fresh surfaces, so this test cannot establish
the correctness of an actual Metal fence implementation.
See [Blood](https://blood-lang.org/) and the [verify library](https://github.com/anomalyco/blood/tree/59f3bad322bfaebf6a4149b0e41a82f015fd9c65/pkg/verify).

## What was tested

I used the released [Blood 0.0.21](https://github.com/anomalyco/blood/releases/tag/v0.0.21)
compiler (`ecd70744`) on x86-64 Linux and reviewed upstream
[commit 59f3bad](https://github.com/anomalyco/blood/tree/59f3bad322bfaebf6a4149b0e41a82f015fd9c65).
The [test package](../experiments/blood) with an FFI grant for `gate_allowed` mirrored the two
operations accepted by [the shared gate](../core/gate.c).

```blood
namespace gateprobe

@export("gate_allowed")
pub fn gate_allowed(nr: u64) -> i32 {
    if nr == 160 || nr == 172 { 1 } else { 0 }
}
```

| Experiment | Result |
| --- | --- |
| Native `blood check`, `blood test`, static library and generated C header | Passed. The C gate and Blood predicate agreed on 131,073 inputs, covering 0 through 65,535 with and without bit 32 set, plus UINT64_MAX. No traps were reported. |
| `--emit ir` for `macos-arm64` and `linux-arm64` with a test entry point | Passed. Clang 19 compiled the function's LLVM IR to ARM64 Mach-O and AArch64 ELF objects. These objects were not linked or executed on ARM. |
| `--target arm64e-apple-darwin` | Compiler rejected the Apple ABI. |
| `--target aarch64-unknown-none` | Compiler rejected the freestanding target. |

This checks a small C interface. It says nothing about kernel throughput,
memory safety under interrupts, GPU performance or frame pacing.

## Reproduce the optional Linux user-space test

From the repository root, with Blood 0.0.21 and Clang 19 on PATH, build and
run the C driver. The default kernel build has no Blood dependency.

```sh
cd experiments/blood
blood --version
blood check
blood test
blood build gateprobe --emit staticlib --emit-header blood_gate.h -o libgate.a
cc -I../../core driver.c ../../core/gate.c libgate.a -lpthread -ldl -lm -o driver
./driver
```

For the optional cross-target check, `--emit ir` produces a directory of
LLVM IR files. The application shard number can change between releases.

```sh
blood build gateprobe.main --emit ir --target macos-arm64 -o macos-arm64.ll
blood build gateprobe.main --emit ir --target linux-arm64 -o linux-arm64.ll
clang -target arm64-apple-macos15 -c macos-arm64.ll/0022-shard_0.ll -o macos-arm64.o
clang -target aarch64-unknown-linux-gnu -c linux-arm64.ll/0022-shard_0.ll -o linux-arm64.o
file macos-arm64.o linux-arm64.o
```

## Kernel blockers

- The [target matrix](https://github.com/anomalyco/blood/blob/v0.0.21/docs/targets.md)
  covers hosted Apple silicon macOS 15+ and Linux ARM64. Apple
  [requires arm64e for Apple silicon kexts](https://developer.apple.com/documentation/systemextensions/implementing-drivers-system-extensions-and-kexts).
  The [compiler profiles](https://github.com/anomalyco/blood/blob/59f3bad322bfaebf6a4149b0e41a82f015fd9c65/compiler/codegen/target_profile.blood)
  expose no freestanding ARM64 profile.
- The tiny Linux static archive still referenced malloc, mmap and pthread
  functions. The [FFI contract](https://github.com/anomalyco/blood/blob/v0.0.21/docs/guide/ffi.md)
  requires checking the thread-local trap code because a failed native export
  can return zero. A zero Linux syscall result often means success.
- Upstream describes [pre-alpha compatibility](https://github.com/anomalyco/blood/blob/59f3bad322bfaebf6a4149b0e41a82f015fd9c65/README.md)
  and [ownership checker gaps](https://github.com/anomalyco/blood/blob/59f3bad322bfaebf6a4149b0e41a82f015fd9c65/.github/SECURITY.md).
  Reconsider privileged use after a freestanding backend, ABI tests, auditable
  allocation and trap behavior, and explicit register and stack constraints
  exist. A compiler change alone cannot provide XNU's scheduling hooks or GPU
  mediation.
