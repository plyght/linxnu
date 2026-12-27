import hashlib
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aurora_blocks as blocks


def rejected(call, *args):
    try:
        call(*args)
    except (ValueError, OSError):
        return
    raise AssertionError("Accepted an invalid Aurora fixture")


def run(directory):
    unit = blocks.BLOCK
    size = blocks.BATCH + unit
    initial = b"A" * size
    expected = hashlib.sha256(initial).hexdigest()
    changed = bytearray(initial)
    changed[0] = 0
    changed[-unit - 1] = 1
    changed[-1] = 2
    digest = hashlib.sha256(changed).hexdigest()
    original, target, source = (directory / name for name in ("original", "target", "source"))
    original.write_bytes(initial)
    original.chmod(0o400)
    limit = blocks.HEADER.size + blocks.RECORD * 3

    def capture(path, disk, name, maximum=limit):
        return blocks._write(path, disk, name, size, expected, maximum)

    def restore(path, disk, maximum=limit):
        return blocks._restore(original, path, disk, size, expected, maximum)

    with tempfile.TemporaryFile() as disk:
        disk.write(changed)
        rejected(blocks.write_fixture, original, disk, target)
        rejected(capture, original, disk, target, limit - 1)
        assert not target.exists()
        assert capture(original, disk, target) == digest
        encoded = target.read_bytes()
        assert len(encoded) == limit
        rejected(capture, original, disk, target)
        assert target.read_bytes() == encoded
        assert capture(original, disk, source) == digest and source.read_bytes() == encoded
        rejected(restore, target, disk)
        disk.seek(0)
        assert disk.read() == changed
    with tempfile.TemporaryFile() as disk:
        rejected(blocks.restore_fixture, original, target, disk)
        rejected(restore, target, disk, limit - 1)
        assert restore(target, disk) == digest and disk.read() == changed
    with tempfile.TemporaryFile() as disk, tempfile.TemporaryFile() as empty:
        disk.write(initial)
        same = directory / "unchanged"
        assert capture(original, disk, same) == expected and same.stat().st_size == blocks.HEADER.size
        assert restore(same, empty) == expected and empty.read() == initial
    print("PASS Aurora fixture round trip, changed blocks only, size limit and deterministic bytes")

    def corrupted(payload):
        source.write_bytes(payload)
        with tempfile.TemporaryFile() as disk:
            rejected(restore, source, disk)

    corrupted(encoded[:-1])
    corrupted(encoded + b"X")
    for offset in (0, 8, 16, 20, 52, blocks.HEADER.size - 1, len(encoded) - 1):
        damaged = bytearray(encoded)
        damaged[offset] ^= 1
        corrupted(damaged)
    start = blocks.HEADER.size
    end = start + blocks.RECORD
    for index in (0, size // unit, 0xffffffff):
        corrupted(encoded[:end] + blocks.INDEX.pack(index) + encoded[end + blocks.INDEX.size:])
    corrupted(encoded[:start] + encoded[end:end + blocks.RECORD] + encoded[start:end] + encoded[end + blocks.RECORD:])
    corrupted(encoded[:start + blocks.INDEX.size] + initial[:unit] + encoded[end:])
    original.chmod(0o600)
    original.write_bytes(b"B" + initial[1:])
    with tempfile.TemporaryFile() as disk:
        rejected(restore, target, disk)
        rejected(capture, original, disk, directory / "wrong")
        assert not (directory / "wrong").exists()
    original.write_bytes(initial)
    print("PASS Aurora fixture rejects altered originals, damaged records, invalid ordering and digest mismatches")

    link = directory / "link"
    link.symlink_to(target)
    redirect = directory / "redirect"
    redirect.symlink_to(directory, target_is_directory=True)
    fifo = directory / "pipe"
    os.mkfifo(fifo)
    with tempfile.TemporaryFile() as disk:
        for unsafe in (link, redirect / target.name, fifo, directory):
            rejected(restore, unsafe, disk)
        os.chmod(target, 0o666)
        rejected(restore, target, disk)
        os.chmod(target, 0o600)
        os.link(target, directory / "hardlink")
        rejected(restore, target, disk)
        (directory / "hardlink").unlink()
        assert os.fstat(disk.fileno()).st_size == 0
        os.fchmod(disk.fileno(), 0o644)
        rejected(restore, target, disk)
        os.fchmod(disk.fileno(), 0o600)
        disk.write(changed)
        rejected(capture, original, disk, link)
        rejected(capture, original, disk, redirect / "unwanted")
        assert not (directory / "unwanted").exists()
    with (directory / "named").open("w+b") as named:
        rejected(restore, target, named)
        assert named.read() == b""
        named.write(changed)
        rejected(capture, original, named, directory / "unwanted")
    assert original.read_bytes() == initial and target.read_bytes() == encoded
    print("PASS Aurora fixture rejects linked, redirected, non-regular and non-private destinations")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder).resolve())
