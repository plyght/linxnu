import fcntl
import hashlib
import mmap
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from volumes import reject


WRITE = b"""read -r release < os-release || exit 11
echo "created in Linux" > round-trip || exit 12
echo "appended in Linux" >> round-trip || exit 13
echo "wrote=$release"
exit 0
"""
VERIFY = b"""read -r line < round-trip || exit 14
echo "read=$line"
if echo changed > round-trip; then exit 15; fi
exit 0
"""


def invoke(command, cwd, fd, action, gpt=False):
    env = {key: val for key, val in os.environ.items()
           if key not in ("LINXNU_SAMPLE_FD", "LINXNU_SAMPLE_GPT", "LINXNU_DURABILITY")}
    if fd is not None:
        env["LINXNU_SAMPLE_FD"] = str(fd)
    if action is not None:
        env["LINXNU_DURABILITY"] = action
    if gpt:
        env["LINXNU_SAMPLE_GPT"] = "4096"
    result = subprocess.run(command, input=VERIFY if action == "verify" else WRITE,
                            pass_fds=() if fd is None else (fd,), env=env, cwd=cwd,
                            timeout=90, capture_output=True)
    if list(cwd.iterdir()):
        raise SystemExit("Linux shell activity reached the host working directory")
    return result


def digest(fd):
    with mmap.mmap(fd, 0, access=mmap.ACCESS_READ) as data:
        return hashlib.sha256(data).digest()


def refused(command, cwd, writer, reader, kind):
    initial = digest(reader)
    reject(invoke(command, cwd, writer, None))
    reject(invoke(command, cwd, writer, "yes"))
    reject(invoke(command, cwd, writer, "write", gpt=True))
    reject(invoke(command, cwd, writer, "verify"))
    reject(invoke(command, cwd, reader, "write"))
    reject(invoke(command, cwd, reader, "verify"))
    flags = fcntl.fcntl(writer, fcntl.F_GETFL)
    fcntl.fcntl(writer, fcntl.F_SETFL, flags | os.O_APPEND)
    reject(invoke(command, cwd, writer, "write"))
    fcntl.fcntl(writer, fcntl.F_SETFL, flags)
    os.fchmod(writer, 0o640)
    reject(invoke(command, cwd, writer, "write"))
    os.fchmod(writer, 0o600)
    fcntl.flock(reader, fcntl.LOCK_EX | fcntl.LOCK_NB)
    reject(invoke(command, cwd, writer, "write"))
    fcntl.flock(reader, fcntl.LOCK_UN)
    with mmap.mmap(reader, 0, access=mmap.ACCESS_READ) as data:
        if kind == "ext4":
            marker = data.find(b"ID=linxnu-test\n")
            if marker < 0:
                raise SystemExit("Expected an ext4 release marker")
            superblock = 1024 + 58
        else:
            marker, = (pos for pos in range(0, len(data), 4096)
                       if data[pos:pos+4] == b"\x28\xb5\x2f\xfd")
            superblock = 64 << 10
    for pos in (superblock, marker):
        byte = os.pread(reader, 1, pos)
        if os.pwrite(writer, bytes([byte[0] ^ 1]), pos) != 1:
            raise SystemExit("Failed to damage a test fixture")
        before = digest(reader)
        reject(invoke(command, cwd, writer, "write"))
        if digest(reader) != before or os.pwrite(writer, byte, pos) != 1:
            raise SystemExit("Damaged input changed during rejection")
    if digest(reader) != initial:
        raise SystemExit("An invalid write request modified the fixture")


def check_filesystem(kind, reader):
    args = (["e2fsck", "-fn"] if kind == "ext4" else
            ["btrfs", "check", "--readonly", "--check-data-csum"])
    if not shutil.which(args[0]):
        print(f"Skipping offline {kind} check, {args[0]} unavailable")
        return
    directory = "/proc/self/fd" if sys.platform == "linux" else "/dev/fd"
    subprocess.run([*args, f"{directory}/{reader}"], pass_fds=(reader,), check=True, timeout=90)


def round_trip(command, root, cwd, kind, size):
    path = Path("build/sample." + kind)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != size:
        raise SystemExit(f"Expected a generated {kind} fixture")
    with path.open("rb") as source, tempfile.NamedTemporaryFile(dir=root, delete=False) as image:
        writer = image.fileno()
        original = digest(source.fileno())
        with open(image.name, "rb") as handle:
            reader = handle.fileno()
            shutil.copyfileobj(source, image)
            image.flush()
            os.fsync(writer)
            reject(invoke(command, cwd, writer, "write"))
            os.unlink(image.name)
            if os.fstat(writer).st_nlink or digest(reader) != original:
                raise SystemExit("Expected an unlinked, unchanged disposable image")
            refused(command, cwd, writer, reader, kind)
            result = invoke(command, cwd, writer, "write")
            counts = re.fullmatch(rb"PASS (ext4|btrfs) write, (\d+) writes, (\d+) syncs\n",
                                  result.stderr)
            if (result.returncode or result.stdout != b"wrote=ID=linxnu-test\n" or not counts or
                    counts[1].decode() != kind or int(counts[2]) < 17 or int(counts[3]) < 2):
                raise SystemExit(f"{kind} write failed: {result!r}")
            changed = digest(reader)
            if changed == original or os.fstat(writer).st_size != size:
                raise SystemExit("Expected changes within the disposable image")
            reject(invoke(command, cwd, writer, "write"))
            image.close()
            result = invoke(command, cwd, reader, "verify")
            if (result.returncode or result.stdout != b"read=created in Linux\n" or
                    result.stderr.count(b"Read-only file system") != 1 or
                    f"PASS {kind} verify, 0 writes, 0 syncs\n".encode() not in result.stderr):
                raise SystemExit(f"{kind} readback failed: {result!r}")
            check_filesystem(kind, reader)
            if digest(reader) != changed or digest(source.fileno()) != original:
                raise SystemExit("Readback modified the disposable image or the source")
            print(f"PASS {kind} disposable image, {int(counts[2])} writes, {int(counts[3])} syncs, "
                  "shell output and 65537 bytes verified in a fresh process, source unchanged")


def test(command):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        cwd = root / "work"
        cwd.mkdir()
        reject(invoke(command, cwd, None, "write"))
        reject(invoke([*command, "unexpected-path"], cwd, None, "write"), 64)
        read_end, write_end = os.pipe()
        try:
            reject(invoke(command, cwd, read_end, "verify"))
            reject(invoke(command, cwd, write_end, "write"))
        finally:
            os.close(read_end)
            os.close(write_end)
        round_trip(command, root, cwd, "ext4", 16 << 20)
        round_trip(command, root, cwd, "btrfs", 128 << 20)
    print("PASS linked, locked, malformed, damaged, reused and unauthorized write requests rejected")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Missing test executable")
    test([str(Path(arg).absolute()) if Path(arg).exists() else arg for arg in sys.argv[1:]])
