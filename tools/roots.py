import fcntl
import hashlib
import io
import json
import mmap
import os
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import uuid
from pathlib import Path, PurePosixPath

from distro import PROGRAMS as ALPINE
from distro import digest, emit, index_registers, require

BASE = Path("build/roots")
PIN = "36091efacd083c1cf5a8c837272530bff4fc72db1fbfdef559f52de0d890bca4"
PROGRAMS = {
    "busybox": ("da988cc7d4ab9d83f1798f6e92cf4aa0ba5b0b8fd2bae5f1c7bd3f882a569c81", 84),
    "musl": ALPINE["musl"],
}
INDEX = "b45a83fac4444c01cd4770397945c9c5096e9ddd357019efb7bef3b5ff05920c"
BYTES = 128 << 20
BLOCK = 4096
LEAF = 16384
PREFIX = 64
INLINE = struct.Struct("<Q5x")
INDEX_PATH = Path("build/root-index.json")


def archive():
    raw = (BASE / "alpine.tar.gz").read_bytes()
    digest(raw, PIN, "Alpine ARM64 root")
    files = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as reader:
        for entry in reader:
            path = PurePosixPath(entry.name)
            require(not path.is_absolute() and ".." not in path.parts and path not in files,
                    "invalid archive path")
            if entry.isfile():
                data = reader.extractfile(entry).read()
                require(len(data) == entry.size, "short archive member")
            else:
                require(entry.isdir() or entry.issym(), "unsupported special file")
                data = None
            files[path] = entry, data
    for path in files:
        for parent in path.parents:
            require(parent not in files or files[parent][0].isdir(), "link as parent")
    for name, path in (("musl", "lib/ld-musl-aarch64.so.1"), ("busybox", "bin/busybox")):
        data = files[PurePosixPath(path)][1]
        digest(data, PROGRAMS[name][0], name)
        (BASE / name).write_bytes(data)
    return files


def populate(root, files):
    root.mkdir(parents=True)
    root.chmod(0o755)
    for parent in {parent for path in files for parent in path.parents if parent.parts and parent not in files}:
        directory = root / parent
        directory.mkdir(exist_ok=True, parents=True)
        directory.chmod(0o755)
    for path, (member, data) in files.items():
        target = root / path
        if member.isdir():
            target.mkdir(exist_ok=True, parents=True)
        elif member.isfile():
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_bytes(data)
        else:
            target.parent.mkdir(exist_ok=True, parents=True)
            target.symlink_to(member.linkname)
        if not member.issym():
            target.chmod(member.mode & 0o1777)
        os.utime(target, (member.mtime, member.mtime), follow_symlinks=False)


def install_image(source, destination):
    try:
        fd = os.open(destination, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        os.link(source, destination)
        source.unlink()
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = os.fstat(fd)
        require(stat.S_ISREG(current.st_mode) and os.path.samestat(current, destination.lstat()),
                "Linux image changed during rebuild")
        source.replace(destination)
    finally:
        os.close(fd)


def split_home(root, files, *, arch=False, generated=False):
    system, home = ("@", "@home") if arch else ("root", "home")
    populate(root / system, files)
    (root / home).mkdir()
    (root / home).chmod(0o755)
    (root / system / "home/linxnu").rename(root / home / "linxnu")
    (root / home / "linxnu/installed-note").write_bytes(b"existing home document\n")
    (root / home / "linxnu/installed-note").chmod(0o644)
    filesystem = str(uuid.uuid4())
    efi = uuid.uuid4().hex[:8].upper()
    root_options = "subvol=/@" if arch else "subvol=root,compress=zstd:1"
    home_options = "subvol=@home" if arch else "subvol=home,compress=zstd:1"
    if generated:
        require(arch, "Expected the Arch subvolume layout")
        flags = "rw,relatime,compress=zstd:3,ssd,discard=async,space_cache=v2,"
        root_options = flags + "subvol=/@"
        home_options = flags + "subvol=/@home"
    table = root / system / "etc/fstab"
    table.write_text(
        f"UUID={filesystem} / btrfs {root_options} 0 0\n"
        f"UUID={filesystem} /home btrfs {home_options} 0 0\n"
        f"UUID={uuid.uuid4()} /boot ext4 defaults 0 2\n"
        f"UUID={efi[:4]}-{efi[4:]} /boot/efi vfat umask=0077 0 2\n")
    table.chmod(0o644)
    return ["-U", filesystem, "--subvol", "rw:" + system, "--subvol", "rw:" + home]


def make_image(kind, files, path, subvolume="systems/alpine", image_size=BYTES):
    require(image_size in (BYTES, 2 * BYTES, 4 * BYTES), "unexpected image size")
    unit = 16384 if kind.endswith("16") else 4096
    with tempfile.TemporaryDirectory(dir=BASE) as tmp:
        root = Path(tmp) / "root"
        image = Path(tmp) / "test.img"
        if kind.startswith("ext4"):
            populate(root, files)
            subprocess.run(["mke2fs", "-F", "-q", "-t", "ext4", "-j", "-b", str(unit),
                            "-E", "root_owner=0:0,lazy_itable_init=0,lazy_journal_init=0",
                            "-d", root, image, str(image_size // unit)], check=True)
            hostname = files.get(Path("etc/hostname"))
            if hostname and hostname[0].isfile():
                subprocess.run(["debugfs", "-w", "-f", "-", image],
                               input=b"set_inode_field /etc/hostname uid 0\nset_inode_field /etc/hostname gid 0\n",
                               check=True)
            subprocess.run(["e2fsck", "-fn", image], check=True)
        else:
            split = kind in ("btrfs-split", "btrfs-at")
            if split:
                options = split_home(root, files, arch=kind == "btrfs-at", generated=kind == "btrfs-at")
                installed_uuid = options[1]
                options[1] = str(uuid.uuid4())
            else:
                roots = [subvolume] if kind.startswith("btrfs") else [subvolume, "second"]
                options = []
                for name in roots:
                    populate(root / name, files)
                    options += ["--subvol", "rw:" + name]
            with image.open("xb") as f:
                f.truncate(image_size)
            subprocess.run(["mkfs.btrfs", "-q", "-s", str(unit), "-n", "16384", "-d", "single",
                            "-m", "dup" if split else "single", "--csum", "crc32c", "--rootdir", root,
                            *options, image],
                           check=True)
            if split:
                subprocess.run(["btrfstune", "-M", installed_uuid, image], check=True)
            subprocess.run(["btrfs", "check", "--readonly", "--check-data-csum", image], check=True)
        require(image.stat().st_size == image_size, "unexpected test size")
        install_image(image, path)


def inline_program(path, data):
    return bool(data and len(data) < LEAF and (data.startswith(b"\x7fELF") or
                (path.parent == PurePosixPath("usr/share/weston") and data.startswith(b"\x89PNG\r\n\x1a\n")) or
                (path.parent == PurePosixPath("usr/bin") and data.startswith(b"#!"))))


def inline_prefix(data, size):
    return INLINE.pack(len(data)) + data[:size]


def stale_prefix(raw, start, data):
    leaf = start - start % LEAF
    pos = start + INLINE.size
    if leaf + LEAF > len(raw) or pos + len(data) > leaf + LEAF:
        return 0
    address, = struct.unpack_from("<Q", raw, leaf + 48)
    generation, _, count, level = struct.unpack_from("<QQIB", raw, leaf + 80)
    table = leaf + 101 + 25 * count
    if level or not count or table > start - 8:
        return 0
    if address != leaf:
        if not address or address % LEAF or address >= len(raw):
            return 0
        block = raw[leaf:leaf + LEAF]
        other = raw.find(block, 0, leaf)
        if other < 0:
            other = raw.find(block, leaf + LEAF)
        if other < 0 or other % LEAF:
            return 0
    version, = struct.unpack_from("<Q", raw, start - 8)
    if not 0 < version <= generation or raw[pos:pos + len(data)] == data:
        return 0
    offset, length = struct.unpack_from("<II", raw, table - 8)
    limit = leaf + 101 + offset
    if limit < pos + PREFIX or limit + length > leaf + LEAF:
        return 0
    size = PREFIX
    while size < len(data) and pos + size < limit and raw[pos + size] == data[size]:
        size += 1
    return size if size < len(data) else 0


def inline_programs(image, files):
    inline = []
    spans = {}
    with image.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as raw:
        for path, (_, data) in files.items():
            if not inline_program(path, data):
                continue
            pos = raw.find(data)
            if pos < 0:
                continue
            name = path.as_posix()
            while pos >= 0:
                end = pos + len(data)
                if pos % BLOCK or any(raw[end:end + (-end % BLOCK)]):
                    spans.setdefault((pos, end), (name,))
                pos = raw.find(data, pos + 1)
            if len(data) <= PREFIX:
                continue
            signature = inline_prefix(data, PREFIX)
            start = raw.find(signature)
            while start >= 0:
                size = stale_prefix(raw, start, data)
                if size:
                    spans.setdefault((start, start + INLINE.size + size), (name, size))
                start = raw.find(signature, start + 1)
        cursor = 0
        for (pos, end), program in sorted(spans.items()):
            require(pos >= cursor, "overlapping inline programs")
            if pos >= cursor + (-cursor % BLOCK):
                inline.append([])
                cursor = pos - pos % BLOCK
            else:
                inline[-1].pop()
            inline[-1].extend([*program, raw[cursor:pos].hex(), raw[end:end + (-end % BLOCK)].hex()])
            cursor = end
    return [list(entry) for entry in dict.fromkeys(map(tuple, inline))]


def metadata(data, scripts=True):
    return b"\x7fELF" not in data and (not scripts or b"#!/" not in data)


def chunks(files, inline=()):
    for _, data in files.values():
        if data:
            for i in range(0, len(data), BLOCK):
                yield data[i:i + BLOCK].ljust(BLOCK, b"\0")
    seen = set()
    for entry in inline:
        require(isinstance(entry, list) and len(entry) >= 3 and isinstance(entry[-1], str) and
                all(type(s) in (str, int) for s in entry) and tuple(entry) not in seen, "invalid inline recipe")
        seen.add(tuple(entry))
        extent = bytearray()
        i = 0
        while i < len(entry) - 1:
            require(isinstance(entry[i], str), "invalid inline path")
            path = PurePosixPath(entry[i])
            i += 1
            require(path in files, "unexpected inline file")
            data = files[path][1]
            require(inline_program(path, data), "invalid inline program")
            if isinstance(entry[i], int):
                size = entry[i]
                require(PREFIX <= size < len(data), "invalid inline prefix length")
                data = inline_prefix(data, size)
                i += 1
            require(i < len(entry) - 1 and isinstance(entry[i], str), "invalid inline metadata")
            prefix = bytes.fromhex(entry[i])
            i += 1
            require(len(prefix) < BLOCK and metadata(prefix) and
                    (not extent or len(prefix) < -len(extent) % BLOCK), "invalid inline metadata")
            extent.extend(prefix)
            extent.extend(data)
        suffix = bytes.fromhex(entry[-1])
        require(len(suffix) < BLOCK and metadata(suffix), "invalid inline metadata")
        extent.extend(suffix)
        require(len(extent) % BLOCK == 0, "misaligned inline extent")
        for pos in range(0, len(extent), BLOCK):
            yield bytes(extent[pos:pos + BLOCK])


def describe(image, files, allow_inline=False, image_size=BYTES):
    require(image_size in (BYTES, 2 * BYTES, 4 * BYTES), "unexpected image size")
    inline = inline_programs(image, files) if allow_inline else []
    dictionary = {data: index for index, data in enumerate(chunks(files, inline))}
    zero = bytes(BLOCK)
    blocks = []
    checksum = hashlib.sha256()
    with image.open("rb") as stream:
        for pos in range(image_size // BLOCK):
            block = stream.read(BLOCK)
            require(len(block) == BLOCK, "short image")
            checksum.update(block)
            if block == zero:
                continue
            if block in dictionary:
                blocks.append([pos, dictionary[block]])
            else:
                require(metadata(block, allow_inline), "unexpected inline program")
                blocks.append([pos, block.rstrip(b"\0").hex()])
    require(sum(isinstance(item[1], int) for item in blocks) > 1500, "missing root payload")
    spec = {"blocks": blocks, "sha256": checksum.hexdigest()}
    if inline:
        spec["inline"] = inline
    image.with_suffix(".json").write_text(json.dumps(spec, separators=(",", ":")))


def materialize(image, files, allow_inline=False, image_size=BYTES):
    require(image_size in (BYTES, 2 * BYTES, 4 * BYTES), "unexpected image size")
    spec = json.loads(image.with_suffix(".json").read_bytes())
    inline = spec.get("inline", [])
    require(not inline or allow_inline, "unexpected inline recipe")
    dictionary = list(chunks(files, inline))
    previous = -1
    with tempfile.TemporaryDirectory(dir=BASE) as tmp:
        path = Path(tmp) / "test.img"
        with path.open("xb") as dest:
            dest.truncate(image_size)
            for pos, source in spec["blocks"]:
                require(isinstance(pos, int) and previous < pos < image_size // BLOCK, "bad index")
                previous = pos
                if isinstance(source, int):
                    require(0 <= source < len(dictionary), "bad block reference")
                    data = dictionary[source]
                else:
                    data = bytes.fromhex(source)
                    require(metadata(data, allow_inline), "unexpected inline program")
                require(0 < len(data) <= BLOCK, "bad block size")
                dest.seek(pos * BLOCK)
                dest.write(data)
        with path.open("rb") as src:
            h = hashlib.sha256()
            for piece in iter(lambda: src.read(65536), b""):
                h.update(piece)
            require(h.hexdigest() == spec["sha256"], "unexpected reconstituted image")
        install_image(path, image)


if __name__ == "__main__":
    files = archive()
    if sys.argv[1:] == ["--index"]:
        INDEX_PATH.write_bytes(index_registers(PROGRAMS, "roots", INDEX))
    elif sys.argv[1:] in (["--images"], ["--materialize"]):
        for kind in ("ext4", "btrfs", "ambiguous", "ext4-16", "btrfs-16"):
            image = BASE / (kind + ".img")
            if sys.argv[1] == "--images":
                make_image(kind, files, image)
                describe(image, files)
            materialize(image, files)
            print("Verified official Alpine release in", kind)
    elif len(sys.argv) in (2, 3) and sys.argv[2:] in ([], ["--linux"]):
        with open(sys.argv[1], "w") as out:
            emit("busybox", "--linux" in sys.argv[2:], out, PROGRAMS, "roots", INDEX_PATH, INDEX)
    else:
        raise SystemExit("Use --index, --images, --materialize or output.s [--linux]")
