import binascii
import fcntl
import hashlib
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path


ID = uuid.UUID("6c5d3481-21ab-48cf-8f03-00459b6a634b").bytes_le
DATA = uuid.UUID("0fc63daf-8483-4772-8e79-3d69d8477de4").bytes_le
ROOT = uuid.UUID("b921b045-1df0-41c3-af44-4c6f280d3fae").bytes_le
APPLE = uuid.UUID("7c3457ef-0000-11aa-aa11-00306543ecac").bytes_le
OTHER = uuid.UUID("df59ea7a-74da-4798-a9b2-53c80d2d1296").bytes_le
DISK = uuid.UUID("724d5550-e8d7-4e04-b408-1054c1a8530f").bytes_le
READ = b"""read -r release < os-release || exit 11
echo "read=$release"
if echo changed > os-release; then exit 12; fi
if echo created > new-file; then exit 13; fi
. ./os-release || exit 14
echo "again=ID=$ID"
exit 0
"""


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(131072), b""):
            h.update(block)
    return h.digest()


def table(source, target, sector, invalid="", selected=ID, *, direct=False, data_partition=False):
    start = (2 << 20) // sector
    source_file = hasattr(source, "fileno")
    info = os.fstat(source.fileno()) if source_file else source.stat()
    if source_file and (not stat.S_ISREG(info.st_mode) or info.st_nlink or info.st_uid != os.geteuid() or
                        stat.S_IMODE(info.st_mode) != 0o600 or info.st_size % sector):
        raise ValueError("Expected a private anonymous filesystem image with whole sectors")
    length = info.st_size // sector
    last = start + length + (1 << 20) // sector - 1
    entries = bytearray(16384)
    backup = last - len(entries) // sector
    kind = APPLE if invalid == "apfs" else DATA if sector == 512 or data_partition else ROOT
    other_id = selected if invalid == "duplicate" else OTHER
    end = start if invalid == "overlap" else start - 1
    struct.pack_into("<16s16sQQ", entries, 0, APPLE, other_id, start // 2, end)
    struct.pack_into("<16s16sQQ", entries, 128, kind, selected, start,
                     last if invalid == "outside" else start + length - 1)
    mbr = bytearray(sector)
    if direct:
        mbr[:32] = b"LINXNU-DIRECT-V1" + selected
    mbr[450] = 0xee
    struct.pack_into("<II", mbr, 454, 1, last)
    mbr[510:512] = b"\x55\xaa"

    def header(lba, peer, array):
        raw = bytearray(sector)
        struct.pack_into("<8sIIIIQQQQ16sQIII", raw, 0, b"EFI PART", 65536, 92, 0, 0,
                         lba, peer, 2 + len(entries) // sector, backup - 1,
                         DISK, array, 128, 128, binascii.crc32(entries))
        struct.pack_into("<I", raw, 16, binascii.crc32(raw[:92]))
        return raw

    original = os.fdopen(os.dup(source.fileno()), "rb") if source_file else source.open("rb")
    with original as f, target.open("xb" if source_file else "wb") as disk:
        f.seek(0)
        disk.write(mbr)
        disk.write(header(1, last, 2))
        disk.write(entries)
        disk.seek(start * sector - 4096)
        disk.write(b"P" * 4096)
        while block := f.read(65536):
            if block.count(0) == len(block):
                disk.seek(len(block), os.SEEK_CUR)
            else:
                disk.write(block)
        disk.write(b"Q" * 4096)
        disk.seek(backup * sector)
        disk.write(entries)
        disk.write(header(last, 1, backup))
        if invalid == "header":
            disk.seek(last * sector)
            disk.write(b"!")
        elif invalid == "mirror":
            disk.seek(backup * sector)
            disk.write(b"!")


def invoke(command, cwd, fd, table_size=0, script=READ, extra=()):
    env = dict(os.environ)
    env.pop("LINXNU_SAMPLE_FD", None)
    env.pop("LINXNU_SAMPLE_GPT", None)
    if fd is not None:
        env["LINXNU_SAMPLE_FD"] = str(fd)
    if table_size:
        env["LINXNU_SAMPLE_GPT"] = str(table_size)
    p = subprocess.run([*command, *extra], input=script, capture_output=True, cwd=cwd,
                       pass_fds=() if fd is None else (fd,), env=env, timeout=60)
    if list(cwd.iterdir()):
        raise SystemExit("Linux shell activity reached the host working directory")
    return p


def reject(result, code=125):
    if result.returncode != code or result.stdout or b"PASS " in result.stderr:
        raise SystemExit(f"Unsafe sample was accepted: {result!r}")


def check(command, cwd, path, kind, size, sector=0):
    before = digest(path)
    with path.open("rb") as f:
        result = invoke(command, cwd, f.fileno(), sector)
    sys.stdout.flush()
    sys.stdout.buffer.write(result.stdout)
    sys.stderr.buffer.write(result.stderr)
    stats = re.search(rb"PASS (ext4|btrfs) unmounted, (\d+) reads, (\d+) bytes requested, (\d+) bytes available",
                      result.stderr)
    if (result.returncode or result.stdout != b"read=ID=linxnu-test\nagain=ID=linxnu-test\n" or
            result.stderr.count(b"Read-only file system") != 2 or not stats or
            stats[1].decode() != kind or int(stats[2]) <= 0 or not 65537 < int(stats[3]) < size or
            int(stats[4]) != size or digest(path) != before):
        raise SystemExit(f"Read-only {kind} session failed, status {result.returncode}")
    print(f"PASS {kind} sector={sector}, all {path.stat().st_size} bytes unchanged")


def test(command):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        cwd = root / "work"
        cwd.mkdir()
        reject(invoke(command, cwd, None, extra=("unexpected-path",)), 64)
        reject(invoke(command, cwd, None))
        with open(os.devnull, "rb") as f:
            reject(invoke(command, cwd, f.fileno()))
        disk = root / "test.img"
        for kind in ("ext4", "btrfs"):
            source = Path("build/sample." + kind)
            size = source.stat().st_size
            check(command, cwd, source, kind, size)
            for sector in (4096, 512):
                table(source, disk, sector)
                check(command, cwd, disk, kind, size, sector)
        source = Path("build/sample.ext4")
        for bad in ("apfs", "duplicate", "overlap", "outside", "header", "mirror"):
            table(source, disk, 4096, bad)
            with disk.open("rb") as f:
                reject(invoke(command, cwd, f.fileno(), 4096))
        shutil.copyfile(source, disk)
        with disk.open("r+b") as f:
            reject(invoke(command, cwd, f.fileno()))
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            with disk.open("rb") as second:
                reject(invoke(command, cwd, second.fileno()))
            f.seek(1024 + 58)
            f.write(b"\x02")
        with disk.open("rb") as f:
            reject(invoke(command, cwd, f.fileno()))
    print("PASS device, writable, locked, invalid GPT and unclean filesystem rejections")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Missing test executable")
    test([str(Path(arg).absolute()) if Path(arg).exists() else arg for arg in sys.argv[1:]])
