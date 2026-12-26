import os
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from attached import Rejected, attached, checked_attachment, diagnostic, hdiutil, reference_image, require
from session import root_image, selection_record
from volumes import digest, table


STAGES = {
    64: "arguments",
    65: "fixture",
    66: "verified attachment",
    67: "distinct sessions",
    68: "first claim",
    69: "competing claim",
    70: "handoff",
    71: "final release",
    72: "session creation",
    73: "disk creation",
    74: "dissenter creation",
    75: "disk identity",
    76: "disk description unavailable",
    77: "test partition already claimed",
    78: "volume path present",
    79: "missing media description flags",
    80: "non-boolean media description flags",
    81: "whole device",
    82: "non-leaf partition",
    83: "writable partition",
}


def invoke(work, image, record, fd=None):
    binary = "check-claims" if fd is None else "attached-claims"
    fds = [image.fileno()] if fd is None else [image.fileno(), fd]
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb", buffering=0) as stream:
        os.set_blocking(reader, False)
        with os.fdopen(writer, "wb", buffering=0) as output:
            require(output.write(record) == len(record), "Short claims test record")
        result = subprocess.run([Path("build", binary).resolve(), *map(str, fds)], stdin=stream,
                                cwd=work, pass_fds=fds, capture_output=True, timeout=20)
    require(not result.stdout and (result.returncode or not result.stderr), "Unexpected claims output")
    return result.returncode


def selection(image, uid, parent, child):
    return selection_record(image, (uid, parent, child, 131 << 20, 512, 2 << 20, 128 << 20, "data"))


def offline(work, path, source, uid):
    with root_image(path), reference_image(path, source, uid) as independent:
        record = selection(independent, uid, "disk7", "disk7s2")
        require(invoke(work, independent, record) == 0, "Independent reference rejected")
    with root_image(path) as image:
        record = selection(image, uid, "disk7", "disk7s2")
        require(invoke(work, image, record) == 0, "Valid claims fixture rejected")
        for index in (0, 16, 24, 32, 40, 44):
            bad = bytearray(record)
            bad[index] ^= 1
            require(invoke(work, image, bad) == 65, "Wrong identity or geometry accepted")
        for bad in (record[:-1], record + b"X"):
            require(invoke(work, image, bad) == 65, "Malformed selection accepted")
    other = work.parent / "other.img"
    for invalid, selected in (("mirror", uid), ("", uuid4())):
        table(source, other, 512, invalid=invalid, selected=selected.bytes_le)
        other.chmod(0o400)
        with root_image(other) as image:
            bad = selection(image, selected, "disk7", "disk7s2")
            require(invoke(work, image, bad) == 65, "Unverified fixture accepted")
        other.unlink()


def test(live):
    if live:
        require(sys.platform == "darwin" and os.geteuid() != 0, "Use an unprivileged macOS runner")
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder).resolve()
        work = base / "work"
        work.mkdir()
        source = base / "stamp"
        uid = uuid4()
        with source.open("xb") as contents:
            contents.write(b"LINXNU-DA-TEST".ljust(16, b"\0") + uid.bytes_le)
            contents.truncate(128 << 20)
        path = base / "test.img"
        table(source, path, 512, selected=uid.bytes_le)
        path.chmod(0o400)
        before = digest(path)
        if live:
            with reference_image(path, source, uid) as image:
                with attached(path) as (parent, child, fd):
                    status = invoke(work, image, selection(image, uid, parent, child), fd)
                if status == 77:
                    print("Refused existing claim on the unmounted test image", flush=True)
                    require(digest(path) == before, "Claimed fixture changed")
                    receipt = hdiutil("attach", "-readonly", "-mount", "optional", "-nobrowse", "-noautoopen",
                                      "-noautofsck", "-plist", "-imagekey", "diskimage-class=CRawDiskImage",
                                      "-drivekey", "linxnu-image-test=readonly", str(path))
                    with checked_attachment(path, receipt) as (parent, child, fd):
                        status = invoke(work, image, selection(image, uid, parent, child), fd)
                require(status == 0, "Claims rehearsal failed at " + STAGES.get(status, "service"))
        else:
            offline(work, path, source, uid)
        require(digest(path) == before and not os.listdir(work), "Claims fixture changed")
    if live:
        print("PASS two Disk Arbitration sessions, busy dissent, handoff and final release")
    else:
        print("PASS claims fixture rejects changed identity, geometry, GPT and marker")


if __name__ == "__main__":
    try:
        require(sys.argv[1:] in (["--run"], ["--offline"]), "Expected --run or --offline")
        test(sys.argv[1] == "--run")
    except Rejected as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit("Claims test failed " + diagnostic(exc))
