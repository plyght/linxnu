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
import time
from pathlib import Path
from uuid import uuid4

from shared_root import exercise
from session import root_image, selection_record, shared_root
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
        if os.path.basename(code.co_filename) in ("attached.py", "claims.py", "session.py", "partition_reader.py",
                                                 "shared_root.py", "volumes.py", "partition_mount.py",
                                                 "access.py", "media.py", "installed.py", "egl_client.py",
                                                 "launcher.py", "launch.py", "metal_desktop.py", "foot.py",
                                                 "pond_settings.py") and code.co_name.isidentifier():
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


def cleanup_parent(receipt, report, path, *, writable=False):
    def whole(record):
        rows = record.get("system-entities")
        require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows),
                "Missing attachment receipt")
        names = [r.get("dev-entry") for r in rows]
        parents = [n for n in names if isinstance(n, str) and re.fullmatch(r"/dev/disk[1-9][0-9]*", n)]
        require(len(parents) == 1, "Unknown test image parent")
        return parents[0]
    parent = whole(receipt)
    current = attachment(report, path)
    require(verify(current, report, path, writable=writable)[0] == parent, "Attachment changed before detach")
    return parent


def verify(receipt, report, path, *, writable=False):
    image = attachment(report, path)
    require(image.get("shadow-path", "") in ("", "<none>") and
            all(image[k] is writable for k in ("writeable", "writable") if k in image),
            "Unexpected attachment mode or shadow image")
    pair = entities(receipt)
    require(entities(image) == pair, "Image attachment changed")
    return pair


def hdiutil(*args):
    result = subprocess.run(["/usr/bin/hdiutil", *args], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=60)
    if args[0] == "detach":
        return result.returncode
    require(result.returncode == 0, "hdiutil " + args[0] + " failed")
    if "-plist" in args:
        report = plistlib.loads(result.stdout)
        require(isinstance(report, dict), "Invalid hdiutil reply")
        return report


@contextlib.contextmanager
def block_node(name):
    before = os.lstat(name)
    require(stat.S_ISBLK(before.st_mode), "Expected a block device")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        current = os.fstat(fd)
        require(stat.S_ISBLK(current.st_mode) and os.path.samestat(current, before) and
                current.st_rdev == before.st_rdev, "Device changed while opening")
        yield fd
    finally:
        os.close(fd)


def detach_image(receipt, path, original, *, writable=False):
    for attempt, delay in enumerate((0, 0.25, 0.5, 1, 2, 4), 1):
        if delay:
            time.sleep(delay)
        require(os.path.samestat(original, path.lstat()), "Test image changed before detach")
        parent = cleanup_parent(receipt, hdiutil("info", "-plist"), path, writable=writable)
        status = hdiutil("detach", parent)
        if not status:
            return
        print(f"Test image detach attempt {attempt} returned status {status}", file=sys.stderr)
    raise Rejected("hdiutil detach failed after six verified attempts")


@contextlib.contextmanager
def device_pair(path, *, writable=False, sector=512):
    original = path.lstat()
    require(stat.S_ISREG(original.st_mode), "Expected a regular test image")
    require(sector in (512, 4096), "Unsupported test sector size")
    geometry = ("-blocksize", "4096") if sector == 4096 else ()
    mode = "readwrite" if writable else "readonly"
    if writable:
        require(original.st_nlink == 1 and original.st_uid == os.geteuid() and
                stat.S_IMODE(original.st_mode) == 0o600, "Expected a private, disposable GPT image")
    receipt = hdiutil("attach", "-" + mode, "-nomount", "-plist", *geometry,
                      "-imagekey", "diskimage-class=CRawDiskImage",
                      "-drivekey", "linxnu-image-test=" + mode, str(path))
    try:
        yield verify(receipt, hdiutil("info", "-plist"), path, writable=writable)
    finally:
        detach_image(receipt, path, original, writable=writable)


@contextlib.contextmanager
def attached(path, *, direct=False, sector=512):
    with device_pair(path, sector=sector) as (parent, child):
        with block_node(child) as fd, contextlib.ExitStack() as stack:
            nodes = Path(parent).name, Path(child).name, fd
            if direct:
                whole = stack.enter_context(block_node(parent))
                nodes += (stack.enter_context(os.fdopen(whole, "rb", buffering=0, closefd=False)),)
            def check_pair():
                report = hdiutil("info", "-plist")
                require(verify(attachment(report, path), report, path) == (parent, child), "Test device changed")
            check_pair()
            yield nodes
            if direct:
                check_pair()


@contextlib.contextmanager
def reference_image(path, source, uid):
    reference = path.with_name("reference.img")
    if os.path.lexists(reference):
        raise Rejected("Expected an empty reference path")
    table(source, reference, 512, selected=uid.bytes_le)
    reference.chmod(0o400)
    expected = digest(path)
    require(not os.path.samefile(reference, path) and digest(reference) == expected,
            "Attachment and reference do not match")
    with root_image(reference) as image:
        yield image
    require(digest(reference) == expected, "Attached image reference changed")


def run(*, direct=False, desktop=None):
    require(sys.platform == "darwin" and os.geteuid() != 0, "Use an unprivileged macOS runner")
    require(desktop is None or (direct and desktop in ("ext4", "btrfs-16")), "Invalid attachment test")
    source = Path("build/desktop-roots", (desktop or "ext4") + ".img")
    command = [Path("build/direct-root" if direct else "build/attached-root").resolve()]
    require(stat.S_ISREG(source.lstat().st_mode), "Expected the generated desktop image")
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder).resolve() / "work"
        work.mkdir()
        path = work.parent / "test.img"
        uid = uuid4()
        table(source, path, 512, selected=uid.bytes_le, direct=direct)
        path.chmod(0o400)
        before = digest(path)
        total, length = path.stat().st_size, source.stat().st_size
        with contextlib.ExitStack() as stack:
            if direct:
                parent, child, fd, image = stack.enter_context(attached(path, direct=True))
            else:
                image = stack.enter_context(reference_image(path, source, uid))
                parent, child, fd = stack.enter_context(attached(path))
            selection = (uid, parent, child, total, 512, 2 << 20, length, "data")
            if direct:
                from discovery import check as discover
                discover([Path("build/direct-inspect").resolve()], image, selection, fd)
            with tempfile.TemporaryFile() as errors:
                try:
                    with shared_root(command, image, work, errors, selection, attached_fd=fd, direct=direct) as root:
                        if desktop is None:
                            exercise(root)
                        else:
                            from launch import mounted_workstation
                            from launcher import check_log, check_window
                            fullscreen = desktop == "btrfs-16"
                            with mounted_workstation(root, work, fullscreen, errors, verify_drawable=True) as state:
                                check_window(state, errors, fullscreen)
                except Exception:
                    errors.seek(0)
                    log = errors.read(1 << 20)
                    for stage in ("protocol", "marker", "ancestry", "metadata", "mounts", "geometry", "identity",
                                  "parent"):
                        if f"Attachment rejected at {stage}\n".encode() in log:
                            raise Rejected("Read-only attachment rejected at " + stage) from None
                    raise
                errors.seek(0)
                log = errors.read(1 << 20)
                marker = b" direct partition reads" if direct else b" verified partition reads"
                require(log.count(b" unmounted, ") == 1 and log.count(marker) == 1,
                        "Missing verified partition reads or clean unmount")
                require(all(token not in log.lower() for token in
                            (str(uid).encode(), uid.bytes_le.hex().encode(), parent.encode())),
                        "Private selection data exposed")
                if desktop is not None:
                    check_log(log, fullscreen, desktop)
        require(not os.listdir(work) and digest(path) == before, "Host directory or test image changed")
    if direct:
        print("PASS direct read-only parent GPT, Linux root clients on the child and unchanged image")
    else:
        print("PASS attached read-only GPT block partition, Linux root clients and unchanged image")


def offline():
    selection = (uuid4(), "disk7", "disk7s2", 259 << 20, 512, 2 << 20, 256 << 20, "data")
    with tempfile.TemporaryFile() as image:
        image.truncate(selection[3])
        selection_record(image, selection)
        try:
            selection_record(image, selection, direct=True)
        except ValueError:
            pass
        else:
            raise Rejected("Regular file accepted as a direct parent")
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
        for check in (verify, cleanup_parent):
            try:
                check(receipt, {"images": images}, path)
            except Rejected:
                continue
            raise Rejected("Unsafe image metadata accepted")
    print("PASS attached image metadata rejects mounted, writable, mismatched and ambiguous devices")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--run"]:
            run()
        elif sys.argv[1:] == ["--direct"]:
            run(direct=True)
        elif sys.argv[1:] == ["--desktop"]:
            for kind in ("ext4", "btrfs-16"):
                run(direct=True, desktop=kind)
        elif len(sys.argv) == 1:
            offline()
        else:
            raise Rejected("Unexpected attached image test option")
    except Rejected as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit("Attached image test failed " + diagnostic(exc))
