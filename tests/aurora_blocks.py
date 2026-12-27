import contextlib
import fcntl
import hashlib
import os
import stat
import struct
from pathlib import Path

from aurora_payload import ROOT_SHA256, ROOT_SIZE


BLOCK = 16 << 10
BATCH = 1 << 20
LIMIT = 96 << 20
MAGIC = b"LXBLOCK1"
HEADER = struct.Struct("<8sQI32s32sI")
INDEX = struct.Struct("<I")
RECORD = INDEX.size + BLOCK


def require(condition, message):
    if not condition:
        raise ValueError(message)


def regular(info, links):
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == links and info.st_uid == os.geteuid() and
            not stat.S_IMODE(info.st_mode) & ~0o644)


@contextlib.contextmanager
def named(path, create=False):
    path = Path(path)
    require(path.name and ".." not in path.parts, "Expected a direct fixture file path")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    parent = os.open(path.anchor or ".", flags)
    try:
        for part in path.parent.parts[bool(path.anchor):]:
            child = os.open(part, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        if create:
            mode = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        else:
            before = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            require(regular(before, 1), "Expected a caller-owned regular fixture input")
            mode = os.O_RDONLY
        fd = os.open(path.name, mode | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
        try:
            info = os.fstat(fd)
            require(regular(info, 1) and (create or os.path.samestat(before, info)), "Unexpected fixture file")
            yield fd, info.st_size
            current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            require(regular(current, 1) and os.path.samestat(info, current) and
                    (create or (info.st_size, info.st_mtime_ns) == (current.st_size, current.st_mtime_ns)),
                    "Fixture file changed during use")
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def anonymous(file, size, writing=False):
    require(os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid(), "Use an unprivileged test runner")
    fd = file.fileno()
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    info = os.fstat(fd)
    require(regular(info, 0) and stat.S_IMODE(info.st_mode) == 0o600 and not flags & os.O_APPEND and
            flags & os.O_ACCMODE in ((os.O_RDWR,) if writing else (os.O_RDONLY, os.O_RDWR)),
            "Expected a private anonymous fixture")
    file.flush()
    info = os.fstat(fd)
    require(info.st_size == size, "Unexpected anonymous fixture length")
    return fd, info.st_mtime_ns


def read(fd, size, offset):
    data = os.pread(fd, size, offset)
    require(len(data) == size, "Short fixture read")
    return data


def write(fd, data, offset):
    remaining = memoryview(data)
    while remaining:
        n = os.pwrite(fd, remaining, offset)
        require(n > 0, "Short fixture write")
        remaining = remaining[n:]
        offset += n


def _write(original, altered, destination, size, expected, limit):
    disk, stamp = anonymous(altered, size)
    before, after = hashlib.sha256(), hashlib.sha256()
    records = bytearray()
    with named(original) as (base, length):
        require(length == size and size > 0 and not size % BLOCK, "Unexpected Aurora root size")
        for offset in range(0, size, BATCH):
            amount = min(BATCH, size - offset)
            old = read(base, amount, offset)
            new = read(disk, amount, offset)
            before.update(old)
            after.update(new)
            if old == new:
                continue
            for start in range(0, amount, BLOCK):
                block = new[start:start + BLOCK]
                if old[start:start + BLOCK] == block:
                    continue
                require(HEADER.size + len(records) + RECORD <= limit, "Aurora fixture exceeds the transport limit")
                records.extend(INDEX.pack((offset + start) // BLOCK))
                records.extend(block)
    require(before.hexdigest() == expected, "Unexpected original Aurora image")
    require(anonymous(altered, size) == (disk, stamp), "Anonymous fixture changed during capture")
    header = HEADER.pack(MAGIC, size, BLOCK, before.digest(), after.digest(), len(records) // RECORD)
    with named(destination, create=True) as (target, length):
        require(length == 0, "Expected a new fixture file")
        write(target, header, 0)
        write(target, records, HEADER.size)
        os.fsync(target)
    return after.hexdigest()


def write_fixture(original, altered, destination):
    return _write(original, altered, destination, ROOT_SIZE, ROOT_SHA256, LIMIT)


def _restore(original, source, altered, size, expected, limit):
    disk, _ = anonymous(altered, 0, writing=True)
    with named(source) as (fd, length):
        require(HEADER.size <= length <= limit, "Unexpected fixture transport length")
        magic, total, block, initial, final, count = HEADER.unpack(read(fd, HEADER.size, 0))
        require((magic, total, block, initial.hex()) == (MAGIC, size, BLOCK, expected) and
                size > 0 and not size % BLOCK and count <= size // BLOCK and length == HEADER.size + count * RECORD,
                "Invalid Aurora fixture header")
        records = read(fd, length - HEADER.size, HEADER.size)
    changes = {}
    previous = -1
    for pos in range(0, len(records), RECORD):
        index, = INDEX.unpack_from(records, pos)
        require(previous < index < size // BLOCK, "Unordered or out-of-range fixture block")
        changes[index * BLOCK] = memoryview(records)[pos + INDEX.size:pos + RECORD]
        previous = index
    before, after = hashlib.sha256(), hashlib.sha256()
    with named(original) as (base, length):
        require(length == size, "Unexpected Aurora root size")
        for offset in range(0, size, BATCH):
            amount = min(BATCH, size - offset)
            data = bytearray(read(base, amount, offset))
            before.update(data)
            for start in range(0, amount, BLOCK):
                replacement = changes.get(offset + start)
                if replacement is not None:
                    require(data[start:start + BLOCK] != replacement, "Redundant fixture block")
                    data[start:start + BLOCK] = replacement
            after.update(data)
            write(disk, data, offset)
    require(before.hexdigest() == expected and after.digest() == final, "Aurora fixture digest mismatch")
    os.fsync(disk)
    anonymous(altered, size, writing=True)
    altered.seek(0)
    return after.hexdigest()


def restore_fixture(original, source, altered):
    return _restore(original, source, altered, ROOT_SIZE, ROOT_SHA256, LIMIT)
