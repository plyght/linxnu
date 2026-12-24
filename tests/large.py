import binascii
import os
import re
import struct
import sys
import tempfile
from pathlib import Path

from btrfs import changed
from root import EXPECTED, SCRIPT
from volumes import APPLE, DATA, DISK, ID, OTHER, ROOT, invoke, reject

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from large import BASE, BLOCK, CASES, SMALL, archive, blocks, checksum, materialize, regular, require

MIB = 1 << 20
STATS = rb"PASS (ext4|btrfs) unmounted, (\d+) reads, (\d+) bytes requested, (\d+) bytes available"


def partition(disk, offset, size, sector, overflow=False):
    start = offset // sector
    length = size // sector
    last = start + length + MIB // sector - 1
    entries = bytearray(16384)
    backup = last - len(entries) // sector
    kind = DATA if sector == 512 else ROOT
    end = (1 << 64) - 1 if overflow else start + length - 1
    struct.pack_into("<16s16sQQ", entries, 0, APPLE, OTHER, start // 2, start - 1)
    struct.pack_into("<16s16sQQ", entries, 128, kind, ID, start, end)
    mbr = bytearray(sector)
    mbr[450] = 0xee
    struct.pack_into("<II", mbr, 454, 1, min(last, 0xffffffff))
    mbr[510:512] = b"\x55\xaa"

    def header(lba, peer, array):
        raw = bytearray(sector)
        struct.pack_into("<8sIIIIQQQQ16sQIII", raw, 0, b"EFI PART", 65536, 92, 0, 0,
                         lba, peer, 2 + len(entries) // sector, backup - 1,
                         DISK, array, 128, 128, binascii.crc32(entries))
        struct.pack_into("<I", raw, 16, binascii.crc32(raw[:92]))
        return raw

    disk.seek(0)
    disk.write(mbr)
    disk.write(header(1, last, 2))
    disk.write(entries)
    disk.seek(offset - BLOCK)
    disk.write(b"P" * BLOCK)
    disk.seek(offset + size)
    disk.write(b"Q" * BLOCK)
    disk.seek(backup * sector)
    disk.write(entries)
    disk.write(header(last, 1, backup))


def snapshot(fd, total):
    info = regular(fd, total)
    return info.st_mtime_ns, checksum(total, blocks(fd, total))


def launch(command, cwd, disk, total, sector, kind=None, size=0):
    disk.flush()
    before = snapshot(disk.fileno(), total)
    with Path(disk.name).open("rb") as src:
        require(os.path.samestat(os.fstat(disk.fileno()), regular(src.fileno(), total)),
                "root image replaced")
        result = invoke(command, cwd, src.fileno(), sector, SCRIPT)
    require(before == snapshot(disk.fileno(), total), "sparse disk changed")
    if not kind:
        reject(result)
        return
    stats = re.search(STATS, result.stderr)
    if (result.returncode or result.stdout != EXPECTED or
            result.stderr.count(b"Read-only file system") != 2 or not stats or
            stats[1].decode() != kind or int(stats[2]) <= 0 or
            not 1000000 < int(stats[3]) < 32 * MIB or int(stats[4]) != size):
        raise SystemExit(f"Unexpected sparse session {result!r}")
    print(f"PASS {kind} root={size} disk={total} sector={sector} read={int(stats[3])}, unchanged")


def ext4_field(block, pos, value):
    data = bytearray(block)
    struct.pack_into("<I", data, pos, value)
    crc = 0xffffffff
    for octet in data[:1020]:
        crc ^= octet
        for _ in range(8):
            crc = (crc >> 1) ^ (0x82f63b78 if crc & 1 else 0)
    struct.pack_into("<I", data, 1020, crc)
    return data


def damaged(command, cwd, disk, kind, size):
    fd = disk.fileno()

    def deny(items):
        for pos, data in items:
            disk.seek(pos)
            disk.write(data)
        launch(command, cwd, disk, size, 0)

    if kind == "ext4":
        sb = os.pread(fd, 1024, 1024)
        flags = struct.unpack_from("<I", sb, 0x60)[0]
        require(ext4_field(sb, 0x60, flags) == sb, "ext4 checksum mismatch")
        deny([(1024, ext4_field(sb, 0x60, flags | 4))])
        deny([(1024, ext4_field(sb, 0x150, 1))])
        deny([(1024, ext4_field(sb, 0xe8, 1))])
        print("PASS ext4 recovery, high block count and orphan rejected")
    else:
        last = 256 << 30
        copies = {p: os.pread(fd, BLOCK, p) for p in (65536, 64 * MIB, last)}
        mirror = copies[last]
        require(changed(mirror, 48, last) == mirror, "missing third Btrfs mirror")
        deny([(last, bytes([mirror[0] ^ 1]) + mirror[1:])])
        generation = struct.unpack_from("<Q", mirror, 72)[0]
        deny([(last, changed(mirror, 72, generation + 1))])
        deny([(pos, changed(data, 96, 16384)) for pos, data in copies.items()])
        deny([(pos, changed(data, 209, size - 16384)) for pos, data in copies.items()])
        print("PASS third mirror corruption, generation mismatch, log replay and wrong size rejected")


def test(command, small):
    files = archive()
    for name, size in CASES.items():
        if small and size > SMALL:
            continue
        kind = name.split("-")[0]
        for sector in ((0,) if small else (0, 512, 4096)):
            with tempfile.TemporaryDirectory(dir=BASE) as folder:
                cwd = Path(folder) / "work"
                cwd.mkdir()
                offset = {0: 0, 512: 3 << 40, 4096: 8 << 30}[sector]
                total = offset + size + (MIB if sector else 0)
                with (Path(folder) / "disk.img").open("x+b") as disk:
                    disk.truncate(total)
                    regular(disk.fileno(), total)
                    expected = materialize(disk, name, files, offset)
                    if sector:
                        partition(disk, offset, size, sector)
                    disk.flush()
                    actual = checksum(size, ((pos - offset, data)
                                             for pos, data in blocks(disk.fileno(), total)
                                             if offset <= pos < offset + size))
                    require(actual == expected, "sparse root reconstruction failed")
                    launch(command, cwd, disk, total, sector, kind, size)
                    if not sector and size > SMALL:
                        damaged(command, cwd, disk, kind, size)
                    if sector == 512 and size > SMALL:
                        partition(disk, offset, size, sector, overflow=True)
                        launch(command, cwd, disk, total, sector)
                        print(f"PASS {kind} overflowing partition end rejected")


if __name__ == "__main__":
    args = sys.argv[1:]
    small = args[:1] == ["--small"]
    if small:
        args.pop(0)
    if not args or (not small and sys.platform != "linux"):
        raise SystemExit("Use [--small] command, full sparse tests require Linux")
    test([str(Path(arg).absolute()) if Path(arg).exists() else arg for arg in args], small)
