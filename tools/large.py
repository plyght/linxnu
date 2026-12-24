import errno
import hashlib
import json
import os
import stat
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from roots import BASE, BLOCK, archive, chunks, populate, require

SMALL = 4 << 30
LARGE = 2 << 40
CASES = {"ext4": SMALL, "btrfs": SMALL, "ext4-16": LARGE, "btrfs-16": LARGE}
LIMIT = 128 << 20
STEP = 1 << 20


def recipe(name):
    return BASE / ("large-" + name + ".json")


def regular(fd, size):
    info = os.fstat(fd)
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == size,
            "expected a private regular file of the requested size")
    require(info.st_blocks * 512 <= LIMIT, "unexpected physical allocation")
    return info


def ranges(fd, size):
    if not hasattr(os, "SEEK_DATA") or not hasattr(os, "SEEK_HOLE"):
        require(size <= SMALL, "missing sparse file support")
        yield 0, size
        return
    cursor = total = 0
    while cursor < size:
        try:
            start = os.lseek(fd, cursor, os.SEEK_DATA)
        except OSError as err:
            if err.errno == errno.ENXIO:
                return
            if not cursor and size <= SMALL and err.errno in (errno.EINVAL, errno.ENOTSUP):
                yield 0, size
                return
            raise
        end = os.lseek(fd, start, os.SEEK_HOLE)
        require(cursor <= start < end <= size and not start % BLOCK and not end % BLOCK,
                "invalid sparse extent")
        total += end - start
        require(total <= LIMIT or size <= SMALL, "too many allocated extents")
        yield start, end
        cursor = end


def blocks(fd, size):
    regular(fd, size)
    empty = bytes(STEP)
    zero = bytes(BLOCK)
    for start, end in ranges(fd, size):
        for pos in range(start, end, STEP):
            count = min(STEP, end - pos)
            data = os.pread(fd, count, pos)
            require(len(data) == count, "short sparse read")
            if data == empty[:count]:
                continue
            for off in range(0, count, BLOCK):
                block = data[off:off+BLOCK]
                if block != zero:
                    yield pos + off, block


def checksum(size, entries):
    h = hashlib.sha256(struct.pack("<Q", size))
    for pos, data in entries:
        h.update(struct.pack("<Q", pos))
        h.update(data)
    return h.hexdigest()


def make_image(root, image, name, files):
    size = CASES[name]
    unit = 16384 if name.endswith("-16") else BLOCK
    with image.open("xb") as dest:
        dest.truncate(size)
        regular(dest.fileno(), size)
    if name.startswith("ext4"):
        populate(root, files)
        subprocess.run(["mke2fs", "-F", "-q", "-t", "ext4", "-j", "-b", str(unit),
                        "-g", "32768", "-T", "largefile4", "-E",
                        "lazy_itable_init=1,lazy_journal_init=1,nodiscard,root_owner=0:0",
                        "-d", root, image], check=True)
        subprocess.run(["e2fsck", "-fn", image], check=True)
    else:
        populate(root / "volumes/current", files)
        (root / "home").mkdir()
        subprocess.run(["mkfs.btrfs", "-q", "-K", "-s", str(unit), "-n", "16384",
                        "-m", "dup", "-d", "single", "--csum", "crc32c", "--rootdir", root,
                        "--subvol", "rw:volumes/current", "--subvol", "rw:home", image], check=True)
        subprocess.run(["btrfs", "check", "--readonly", "--check-data-csum", image], check=True)


def describe(name, files):
    size = CASES[name]
    with tempfile.TemporaryDirectory(dir=BASE) as folder:
        image = Path(folder) / "sample.img"
        make_image(Path(folder) / "tree", image, name, files)
        with image.open("rb") as src:
            data = list(blocks(src.fileno(), size))
        source = list(chunks(files))
        table = {block: i for i, block in enumerate(source)}
        extra, refs = [], []
        for pos, block in data:
            if block not in table:
                require(b"\x7fELF" not in block, "unexpected inline ELF")
                table[block] = len(source) + len(extra)
                extra.append(block.rstrip(b"\0").hex())
            refs.append([pos, table[block]])
        require(sum(index < len(source) for _, index in refs) > 1500, "missing Alpine payload")
        spec = {"blocks": refs, "metadata": extra, "sha256": checksum(size, data)}
        output = Path(folder) / "recipe.json"
        output.write_text(json.dumps(spec, separators=(",", ":")))
        output.replace(recipe(name))
        print(f"Verified sparse {name}, {size} bytes, {len(refs)} nonzero blocks")


def materialize(dest, name, files, offset=0):
    size = CASES[name]
    fd = dest.fileno()
    total = os.fstat(fd).st_size
    regular(fd, total)
    require(0 <= offset <= total - size and offset % BLOCK == 0, "invalid root offset")
    info = recipe(name).lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_size <= LIMIT, "invalid recipe file")
    spec = json.loads(recipe(name).read_bytes())
    source = list(chunks(files))
    require(len(spec["metadata"]) <= len(spec["blocks"]) <= LIMIT // BLOCK, "too many blocks")
    for raw in spec["metadata"]:
        block = bytes.fromhex(raw)
        require(0 < len(block) <= BLOCK and b"\x7fELF" not in block, "bad metadata")
        source.append(block.ljust(BLOCK, b"\0"))
    last = -1
    for pos, index in spec["blocks"]:
        require(type(pos) is int and last < pos < size and pos % BLOCK == 0, "invalid offset")
        require(type(index) is int and 0 <= index < len(source), "bad block reference")
        dest.seek(offset + pos)
        require(dest.write(source[index]) == BLOCK, "short image write")
        last = pos
    expected = checksum(size, ((pos, source[i]) for pos, i in spec["blocks"]))
    require(expected == spec["sha256"], "invalid sparse image recipe")
    return expected


if __name__ == "__main__":
    if sys.argv[1:] != ["--images"] or sys.platform != "linux":
        raise SystemExit("Use --images on Linux with cached Alpine root files")
    release = archive()
    for case in CASES:
        describe(case, release)
