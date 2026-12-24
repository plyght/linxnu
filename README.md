# linxnu

ARM64 cooperative Linux kernel research. Experimental, pre-alpha, **not a macOS installer**.

The lab starts a real, pinned [Linux Kernel Library](https://github.com/lkl/linux) build and a small test host at EL1. An EL0 probe uses Linux system calls. The board model runs under QEMU TCG with EL2 disabled. This is a test fixture for the kernel port. It cannot launch a desktop on macOS. There is no access to physical storage.

On Linux with GCC for AArch64, GNU binutils, make, Git, flex, bison, bc, libelf and OpenSSL development headers, Python 3 and qemu-system-aarch64, run:

```sh
make linux
make test
```

`make check` runs the native gate tests on Linux or macOS.
