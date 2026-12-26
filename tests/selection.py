import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from shared_root import exercise
from discovery import check as discover
from session import root_env, root_image, selection_record, shared_root
from volumes import OTHER, digest, table


def rejected(command, image, cwd, payload):
    fd, writer = os.pipe()
    with os.fdopen(fd, "rb", buffering=0):
        os.set_blocking(fd, False)
        with os.fdopen(writer, "wb", buffering=0) as stream:
            stream.write(payload)
        result = subprocess.run(command, input=b"exit 0\n", env=root_env(image, fd),
                                pass_fds=(image.fileno(), fd), cwd=cwd, capture_output=True, timeout=30)
        if result.returncode != 125 or result.stdout or b"PASS " in result.stderr:
            raise ValueError("Unsafe GPT image selection accepted")


def check(command, reader, path, sector, cwd):
    source = cwd.parent / "disk.img"
    uid = uuid4()
    table(path, source, sector, selected=uid.bytes_le)
    before = digest(source)
    kind = "data" if sector == 512 else "ARM64 root"
    size = source.stat().st_size
    selection = (uid, "disk7", "disk7s2", size, sector, 2 << 20, path.stat().st_size, kind)
    with root_image(source) as image, tempfile.TemporaryFile() as errors:
        discover(reader, image, selection)
        with shared_root(command, image, cwd, errors, selection=selection) as root:
            exercise(root)
        errors.seek(0)
        log = errors.read(1 << 20)
        if (log.count(b" unmounted, ") != 1 or str(uid).encode() in log or
                uid.bytes_le.hex().encode() in log or b"disk7" in log):
            raise ValueError("Missing clean unmount or private selection data exposed")
        record = selection_record(image, selection)
        fields = struct.unpack("<16sQQQII", record)
        for index, replacement in enumerate((OTHER, size + sector, 1 << 20, fields[3] - 4096,
                                             4096 if sector == 512 else 512, 3 - fields[5])):
            values = list(fields)
            values[index] = replacement
            rejected(command, image, cwd, struct.pack("<16sQQQII", *values))
        for bad in (record[:-1], record + b"\0", bytes(16) + record[16:]):
            rejected(command, image, cwd, bad)
        for index, replacement in ((0, "invalid"), (1, "disk0"), (2, "disk7"), (3, size - sector),
                                   (4, 1024), (5, 0), (6, size), (7, "EFI")):
            changed = list(selection)
            changed[index] = replacement
            try:
                selection_record(image, tuple(changed))
            except ValueError:
                continue
            raise ValueError("Invalid metadata passed image selection checks")
    if os.listdir(cwd) or digest(source) != before:
        raise ValueError("Host directory or GPT image changed")
    print(f"PASS {sector}-byte GPT Linux selection, metadata changes and malformed records rejected")


if __name__ == "__main__":
    command, reader = ([*sys.argv[2:-2], Path(binary).resolve()] for binary in sys.argv[-2:])
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder) / "work"
        work.mkdir()
        for block in (512, 4096):
            check(command, reader, Path(sys.argv[1]), block, work)
