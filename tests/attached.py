import builtins
import contextlib
import errno
import os
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from shared_root import exercise
from session import root_image, shared_root
from volumes import digest, table


class Rejected(Exception):
    pass


def diagnostic(exc):
    cls = type(exc)
    safe = (Rejected, plistlib.InvalidFileException, subprocess.TimeoutExpired, subprocess.CalledProcessError)
    name = cls.__name__ if cls in safe or vars(builtins).get(cls.__name__) is cls else "Exception"
    number = exc.errno if isinstance(exc, OSError) else None
    if type(number) is not int or number not in errno.errorcode:
        number = "none"
    function, line = "main", 0
    trace = exc.__traceback__
    while trace:
        code = trace.tb_frame.f_code
        if os.path.basename(code.co_filename) in ("attached.py", "claims.py", "session.py",
                                                 "shared_root.py", "volumes.py") and code.co_name.isidentifier():
            function, line = code.co_name, trace.tb_lineno
        trace = trace.tb_next
    return f"type={name} errno={number} function={function} line={line}"


def require(ok, reason):
    if not ok:
        raise Rejected(reason)


def entities(record):
    rows = record.get("system-entities")
    require(isinstance(rows, list) and len(rows) == 3 and all(isinstance(r, dict) for r in rows),
            "Unexpected attached image layout")
    require(all(r.get("mount-point", "") == "" and r.get("mounted", False) is False for r in rows),
            "Test image has a mounted volume")
    names = [r.get("dev-entry") for r in rows]
    require(all(isinstance(n, str) for n in names), "Incomplete attachment metadata")
    parents = [n for n in names if re.fullmatch(r"/dev/disk[1-9][0-9]*", n)]
    require(len(parents) == 1, "Ambiguous image parent")
    parent = parents[0]
    require(set(names) == {parent, parent + "s1", parent + "s2"}, "Unexpected attached partition")
    return parent, parent + "s2"


def attachment(report, path):
    rows = report.get("images")
    require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows), "Invalid image report")
    matches = [r for r in rows if r.get("image-path") == str(path)]
    require(len(matches) == 1, "Could not identify the temporary image")
    return matches[0]


def cleanup_parent(receipt, report, path):
    def whole(record):
        rows = record.get("system-entities")
        require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows),
                "Missing attachment receipt")
        names = [r.get("dev-entry") for r in rows]
        parents = [n for n in names if isinstance(n, str) and re.fullmatch(r"/dev/disk[1-9][0-9]*", n)]
        require(len(parents) == 1, "Unknown test image parent")
        return parents[0]
    parent = whole(receipt)
    require(whole(attachment(report, path)) == parent, "Attachment changed before detach")
    return parent


def verify(receipt, report, path):
    image = attachment(report, path)
    require(image.get("shadow-path", "") in ("", "<none>") and
            all(image.get(k, False) is False for k in ("writeable", "writable")),
            "Unexpected writable or shadow image")
    pair = entities(receipt)
    require(entities(image) == pair, "Image attachment changed")
    return pair


def hdiutil(*args):
    result = subprocess.run(["/usr/bin/hdiutil", *args], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=60)
    require(result.returncode == 0, "hdiutil " + args[0] + " failed")
    if "-plist" in args:
        report = plistlib.loads(result.stdout)
        require(isinstance(report, dict), "Invalid hdiutil reply")
        return report


@contextlib.contextmanager
def attached(path):
    receipt = hdiutil("attach", "-readonly", "-nomount", "-plist",
                      "-imagekey", "diskimage-class=CRawDiskImage",
                      "-drivekey", "linxnu-image-test=readonly", str(path))
    try:
        parent, child = verify(receipt, hdiutil("info", "-plist"), path)
        before = os.lstat(child)
        require(stat.S_ISBLK(before.st_mode), "Expected a block partition")
        fd = os.open(child, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            current = os.fstat(fd)
            require(stat.S_ISBLK(current.st_mode) and os.path.samestat(current, before) and
                    current.st_rdev == before.st_rdev, "Partition changed while opening")
            verify(receipt, hdiutil("info", "-plist"), path)
            yield Path(parent).name, Path(child).name, fd
        finally:
            os.close(fd)
    finally:
        parent = cleanup_parent(receipt, hdiutil("info", "-plist"), path)
        hdiutil("detach", parent)


def run():
    require(sys.platform == "darwin" and os.geteuid() != 0, "Use an unprivileged macOS runner")
    source = Path("build/desktop-roots/ext4.img")
    command = [Path("build/attached-root").resolve()]
    require(stat.S_ISREG(source.lstat().st_mode), "Expected the generated desktop image")
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder).resolve() / "work"
        work.mkdir()
        path = work.parent / "test.img"
        uid = uuid4()
        table(source, path, 512, selected=uid.bytes_le)
        path.chmod(0o400)
        before = digest(path)
        with attached(path) as (parent, child, fd), root_image(path) as image:
            selection = (uid, parent, child, path.stat().st_size, 512, 2 << 20, source.stat().st_size, "data")
            with tempfile.TemporaryFile() as errors:
                try:
                    with shared_root(command, image, work, errors, selection, attached_fd=fd) as root:
                        exercise(root)
                except Exception:
                    errors.seek(0)
                    log = errors.read(1 << 20)
                    for stage in ("protocol", "marker", "ancestry", "metadata", "mounts", "geometry", "identity"):
                        if f"Attachment rejected at {stage}\n".encode() in log:
                            raise Rejected("Read-only attachment rejected at " + stage) from None
                    raise
                errors.seek(0)
                log = errors.read(1 << 20)
                require(log.count(b" unmounted, ") == 1 and log.count(b" verified partition reads") == 1,
                        "Missing verified partition reads or clean unmount")
                require(all(token not in log.lower() for token in
                            (str(uid).encode(), uid.bytes_le.hex().encode(), parent.encode())),
                        "Private selection data exposed")
        require(not os.listdir(work) and digest(path) == before, "Host directory or test image changed")
    print("PASS attached read-only GPT block partition, Linux root clients and unchanged image")


def offline():
    try:
        raise BlockingIOError(errno.EAGAIN, "private", "/dev/disk7s2")
    except BlockingIOError as exc:
        expected = f"type=BlockingIOError errno={errno.EAGAIN} function=offline line={exc.__traceback__.tb_lineno}"
        require(diagnostic(exc) == expected, "Unsafe attachment diagnostic")
    require(diagnostic(type("private", (Exception,), {})("secret")) ==
            "type=Exception errno=none function=main line=0", "Unsafe exception type exposed")
    names = ("/dev/disk7", "/dev/disk7s1", "/dev/disk7s2")
    path = Path("test.img")

    def record(paths):
        return {"system-entities": [{"dev-entry": n} for n in paths]}

    receipt = record(names)
    info = dict(receipt, writeable=False)
    info["image-path"] = str(path)
    require(verify(receipt, {"images": [info]}, path) == (names[0], names[2]), "Valid test reply rejected")
    require(cleanup_parent(record(names[:1]), {"images": [info]}, path) == names[0], "Could not detach by receipt")
    for candidate in (record(names[1:]), record(("/dev/disk8",)), record((names[0], names[0]))):
        try:
            cleanup_parent(candidate, {"images": [info]}, path)
        except Rejected:
            continue
        raise Rejected("Ambiguous cleanup target accepted")
    bad = [[], [info, info], [{}]]
    for key, value in (("image-path", "other"), ("writeable", True), ("writable", 1),
                       ("shadow-path", "present")):
        bad.append([{**info, key: value}])
    for paths in (names[:2], (*names, names[2]), (*names[:2], names[1]), (*names[:2], "/dev/rdisk7s2"),
                  (*names[:2], "/dev/disk8s2"), (*names[:2], "/dev/disk7s2/.."),
                  tuple(n.replace("7", "8") for n in names)):
        bad.append([{**info, **record(paths)}])
    for name in names:
        mounted = record(names)
        mounted["system-entities"][names.index(name)]["mount-point"] = "mounted"
        bad.append([{**info, **mounted}])
    for images in bad:
        try:
            verify(receipt, {"images": images}, path)
        except Rejected:
            continue
        raise Rejected("Unsafe image metadata accepted")
    print("PASS attached image metadata rejects mounted, writable, mismatched and ambiguous devices")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--run"]:
            run()
        elif len(sys.argv) == 1:
            offline()
        else:
            raise Rejected("Unexpected attached image test option")
    except Rejected as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit("Attached image test failed " + diagnostic(exc))
