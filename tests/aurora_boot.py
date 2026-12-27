import argparse
import contextlib
import fcntl
import hashlib
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

F_GET_SEALS = getattr(fcntl, "F_GET_SEALS", 1034)
MODULES = Path("root/usr/lib/modules/7.3.0-1-100-ARCH")
FILES = {
    "vmlinuz": (37685760, "a6134fa5444f02c5b9beee45d809f128433fce2ef89b3af9a05c2ba196e8dbad"),
    "kernel/drivers/virtio/virtio_mmio.ko": (23609, "aca8ec09eb58db2b9ece1d77f048d299ba52194f3142ab1a74b8818c56245622"),
    "kernel/lib/raid/xor/xor.ko": (21753, "3971eefec019edcc7627192b800ac4f71511d34f2df50763b222b262f50074dc"),
    "kernel/lib/raid/raid6/raid6_pq.ko": (114049, "3b27a4ba73edb9ea6031410985b20bb2a3af277c2c6eac6c1652de0070876f33"),
    "kernel/fs/btrfs/btrfs.ko": (3282105, "3c0088287237e70971e2e1be2304d7b6f483b08143c5e246ded74f1e817437e1"),
}
KERNELS = {
    MODULES.name: FILES,
    "7.4.0-aurora22": {
        "vmlinuz": (38652416, "4551d920f7e51701577f8ea446767edd1271e55c4c6308735afe794c51348b55"),
        "kernel/drivers/virtio/virtio_mmio.ko": (23681, "b61b7439edab1483189e9d900c1b31761c74426220ac3095875abb3967474c7c"),
        "kernel/lib/raid/xor/xor.ko": (22689, "f8406623b92ec0901184f050cd5eb808e36ba18866949918d26df17e50444b82"),
        "kernel/lib/raid/raid6/raid6_pq.ko": (114121, "874a90a6bf9698a2ad55260debc530711705c399cf553f43345e3d7035532da5"),
        "kernel/fs/btrfs/btrfs.ko": (3292913, "c560ce7e6c02e0c529113e22de409e5298830df628002f9230acabec024ce52b"),
    },
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


@contextlib.contextmanager
def disposable(fd, writable):
    require(sys.platform == "linux" and os.getuid() == os.geteuid() != 0 and fd >= 3, "Use a regular Linux user")
    info = os.fstat(fd)
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600 and info.st_uid == os.geteuid() and
            not info.st_nlink and info.st_size == 4822401024 and
            flags & (os.O_ACCMODE | os.O_APPEND | os.O_PATH) == (os.O_RDWR if writable else os.O_RDONLY) and
            os.readlink(f"/proc/self/fd/{fd}") == "/memfd:aurora-arch-minimal-root (deleted)" and
            fcntl.fcntl(fd, F_GET_SEALS) >= 0, "Expected the private Aurora test memfd in the requested mode")
    with open(f"/proc/self/fd/{fd}", "r+b" if writable else "rb") as image:
        disk = image.fileno()
        require(os.path.samestat(os.fstat(disk), info), "Test volume changed")
        fcntl.flock(disk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(os.pread(disk, 8, 65536 + 64) == b"_BHRfS_M", "Expected a Btrfs test volume")
        yield disk


def restore(fd, directory, kernel=MODULES.name):
    for name in KERNELS[kernel]:
        parts = (MODULES.with_name(kernel) / name).parts
        pattern = "^/(|" + "(|/".join(part.replace(".", "[.]") for part in parts) + ")" * len(parts) + "$"
        subprocess.run(["btrfs", "restore", "--path-regex", pattern, f"/proc/self/fd/{fd}", directory],
                       pass_fds=(fd,), stdin=subprocess.DEVNULL, check=True, timeout=60)


def initramfs(directory, init, kernel=MODULES.name):
    archive = bytearray()

    def member(name, mode, data=b"", major=0, minor=0):
        path = name.encode("ascii") + b"\0"
        fields = (len(archive) + 1, mode, 0, 0, 2 if stat.S_ISDIR(mode) else 1, 0, len(data),
                  0, 0, major, minor, len(path), 0)
        archive.extend(b"070701" + "".join(f"{field:08x}" for field in fields).encode("ascii") + path)
        archive.extend(bytes(-len(archive) % 4))
        archive.extend(data)
        archive.extend(bytes(-len(archive) % 4))

    for name in ("dev", "proc", "sys", "root"):
        member(name, stat.S_IFDIR | 0o755)
    member("dev/console", stat.S_IFCHR | 0o600, major=5, minor=1)
    member("init", stat.S_IFREG | 0o755, init)
    for name, (size, digest) in KERNELS[kernel].items():
        path = directory / MODULES.with_name(kernel) / name
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_size == size and
                hashlib.sha256(data := path.read_bytes()).hexdigest() == digest, "Unexpected Aurora file " + name)
        if name.endswith(".ko"):
            member(path.name, stat.S_IFREG | 0o400, data)
    member("TRAILER!!!", 0)
    return archive


def diagnostic(output):
    progress = (b"Booting Linux", b"Run /init", b"Aurora init started", b"Aurora mounted root and home",
                b"Aurora running desktop setup", b"Aurora creating test account", b"PASS Aurora completed first boot",
                b"PASS Aurora Bash", b"PASS Aurora unmounted", b"Kernel panic")
    for label in progress:
        if label in output:
            print(label.decode("ascii"), file=sys.stderr)
    for line in output.splitlines():
        if line.startswith(b"FAIL "):
            print(line.decode("ascii", errors="replace")[:144], file=sys.stderr)


def boot(fd, init, writable=False, *, kernel=MODULES.name, gnome=False, vim=False, provision=False):
    require(not provision or (writable and not gnome and not vim and kernel == "7.4.0-aurora22"),
            "Provisioning needs the writable Aurora test installer")
    require(not vim or not (gnome or writable), "The Vim document check needs an independent read-only boot")
    info = init.lstat()
    require(stat.S_ISREG(info.st_mode) and 64 <= info.st_size <= 4 << 20, "Build the ARM64 test init first")
    executable = init.read_bytes()
    require(executable.startswith(b"\x7fELF\x02\x01") and executable[18:20] == b"\xb7\x00", "Expected ARM64 init")
    with disposable(fd, writable) as disk, tempfile.TemporaryDirectory() as folder:
        directory = Path(folder)
        restore(disk, directory, kernel)
        image = directory / "initrd"
        image.write_bytes(initramfs(directory, executable, kernel))
        mode = ("gnome-" if gnome else "vim-" if vim else "") + ("write" if writable else "read")
        if provision:
            from aurora_payload import ROOT_SHA256
            with open(f"/proc/self/fd/{disk}", "rb") as installation:
                require(hashlib.file_digest(installation, "sha256").hexdigest() == ROOT_SHA256,
                        "Provisioning requires the unchanged Aurora installer")
            mode = "provision"
        drive = f"if=none,id=one,file=/proc/self/fd/{disk},format=raw,readonly=" + ("off" if writable else "on")
        command = [
            "qemu-system-aarch64", "-nodefaults", "-machine", "virt,gic-version=3", "-cpu", "cortex-a76",
            "-smp", "1", "-accel", "tcg,thread=single", "-m", "640", "-display", "none", "-serial", "stdio",
            "-monitor", "none", "-nic", "none", "-no-reboot", "-kernel", directory / MODULES.with_name(kernel) / "vmlinuz",
            "-initrd", image, "-append", "console=ttyAMA0 earlycon loglevel=6 panic=1 rdinit=/init -- " + mode,
            "-drive", drive, "-device", "virtio-blk-device,drive=one,logical_block_size=4096,"
            "physical_block_size=4096,discard=off,write-zeroes=off",
        ]
        try:
            result = subprocess.run(command, pass_fds=(disk,), stdin=subprocess.DEVNULL, timeout=150,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except subprocess.TimeoutExpired as error:
            diagnostic(error.stdout or b"")
            raise ValueError("Aurora boot timed out") from error
    lines = result.stdout.splitlines()
    if provision:
        marker = b"PASS Aurora completed first boot and prepared the test home"
    elif vim:
        marker = b"PASS Aurora Bash read the Vim edit"
    elif gnome:
        marker = b"PASS Aurora Bash created the GNOME document" if writable else b"PASS Aurora Bash read the GNOME edit"
    else:
        marker = (b"PASS Aurora Bash edited the desktop document" if writable else
                  b"PASS Aurora Bash read the returned document")
    if (result.returncode or lines.count(marker) != 1 or lines.count(b"PASS Aurora unmounted home and root") != 1 or
            any(line.startswith(b"FAIL ") or b"Kernel panic" in line for line in lines)):
        diagnostic(result.stdout)
        raise ValueError("Aurora did not verify the installed documents and close cleanly")
    print(marker.decode() + " and verified ownership, permissions and clean unmount")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False,
                                     description="Boot Aurora's 16 KiB kernel on the disposable desktop test memfd")
    parser.add_argument("--fd", type=int, required=True)
    parser.add_argument("--kernel", choices=tuple(KERNELS), default=MODULES.name)
    parser.add_argument("--init", type=Path, default=Path("build/aurora-boot-init"))
    parser.add_argument("--write-fixture", action="store_true", help="First pass only, edit the test documents")
    parser.add_argument("--gnome", action="store_true", help="Check the GNOME Text Editor document")
    parser.add_argument("--vim", action="store_true", help="Verify the installed note edited by Vim on a read-only boot")
    args = parser.parse_args()
    try:
        boot(args.fd, args.init, args.write_fixture, kernel=args.kernel, gnome=args.gnome, vim=args.vim)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
