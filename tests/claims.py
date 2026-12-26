import os
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from attached import Rejected, attached, diagnostic, reference_image, require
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
    84: "fixture claim changed before the request",
    85: "fixture holder declined release as busy",
    86: "fixture release not permitted",
    87: "fixture claim requires privileges",
    88: "fixture claim timed out",
    89: "reader claim",
    90: "claimed partition read",
    91: "reader release",
}


def invoke(work, image, record, fd=None, *, negotiate=False, reader=False):
    binary = "check-claims" if fd is None else "attached-claims"
    if reader:
        binary = "reader-claims"
    fds = [image.fileno()] if fd is None else [image.fileno(), fd]
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb", buffering=0) as stream:
        os.set_blocking(reader, False)
        with os.fdopen(writer, "wb", buffering=0) as output:
            require(output.write(record) == len(record), "Short claims test record")
        args = ["--request-fixture-release"] if negotiate else []
        result = subprocess.run([Path("build", binary).resolve(), *map(str, fds), *args], stdin=stream,
                                cwd=work, pass_fds=fds, capture_output=True, timeout=40)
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
                    record = selection(image, uid, parent, child)
                    status = invoke(work, image, record, fd)
                    if status == 77:
                        require(digest(path) == before, "Claimed fixture changed")
                        print("Awaiting Disk Arbitration on the marked blank test partition", flush=True)
                        status = invoke(work, image, record, fd, negotiate=True)
                require(status == 0, "Claims rehearsal failed at " + STAGES.get(status, "service"))
                with attached(path) as (parent, child, fd):
                    record = selection(image, uid, parent, child)
                    for _ in range(2):
                        status = invoke(work, image, record, fd, reader=True)
                        require(status == 0, "Reader rehearsal failed at " + STAGES.get(status, "service"))
        else:
            offline(work, path, source, uid)
        require(digest(path) == before and not os.listdir(work), "Claims fixture changed")
    if live:
        print("PASS two Disk Arbitration sessions, busy dissent, handoff and final release")
        print("PASS worker thread claimed a fresh read-only attachment, verified it and claimed it again")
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
