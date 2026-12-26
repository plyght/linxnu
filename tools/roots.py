import hashlib
import io
import json
import mmap
import os
import subprocess
import sys
import tarfile
import tempfile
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
            subprocess.run(["e2fsck", "-fn", image], check=True)
        else:
            roots = [subvolume] if kind.startswith("btrfs") else [subvolume, "second"]
            options = []
            for name in roots:
                populate(root / name, files)
                options += ["--subvol", "rw:" + name]
            with image.open("xb") as f:
                f.truncate(image_size)
            subprocess.run(["mkfs.btrfs", "-q", "-s", str(unit), "-n", "16384", "-d", "single",
                            "-m", "single", "--csum", "crc32c", "--rootdir", root, *options, image],
                           check=True)
            subprocess.run(["btrfs", "check", "--readonly", "--check-data-csum", image], check=True)
        require(image.stat().st_size == image_size, "unexpected test size")
        image.replace(path)


def inline_program(path, data):
    return bool(data and len(data) < 16384 and (data.startswith(b"\x7fELF") or
                (path.parent == PurePosixPath("usr/bin") and data.startswith(b"#!"))))


def inline_programs(image, files):
    inline = []
    spans = {}
    with image.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as raw:
        for path, (_, data) in files.items():
            if not inline_program(path, data):
                continue
            pos = raw.find(data)
            while pos >= 0:
                end = pos + len(data)
                if pos % BLOCK or any(raw[end:end + (-end % BLOCK)]):
                    spans.setdefault((pos, end), path.as_posix())
                pos = raw.find(data, pos + 1)
        cursor = 0
        for (pos, end), name in sorted(spans.items()):
            require(pos >= cursor, "overlapping inline programs")
            if pos >= cursor + (-cursor % BLOCK):
                inline.append([])
                cursor = pos - pos % BLOCK
            else:
                inline[-1].pop()
            inline[-1].extend([name, raw[cursor:pos].hex(), raw[end:end + (-end % BLOCK)].hex()])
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
        require(isinstance(entry, list) and len(entry) >= 3 and len(entry) % 2 and
                all(isinstance(s, str) for s in entry) and tuple(entry) not in seen, "invalid inline recipe")
        seen.add(tuple(entry))
        extent = bytearray()
        for i in range(0, len(entry) - 1, 2):
            path = PurePosixPath(entry[i])
            require(path in files, "unexpected inline file")
            data = files[path][1]
            require(inline_program(path, data), "invalid inline program")
            prefix = bytes.fromhex(entry[i + 1])
            require(len(prefix) < BLOCK and metadata(prefix) and
                    (not i or len(prefix) < -len(extent) % BLOCK), "invalid inline metadata")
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
        path.replace(image)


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
