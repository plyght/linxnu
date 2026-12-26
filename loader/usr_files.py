import hashlib
import os
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path

XKB = Path("usr/share/X11/xkb")
KEYMAP = Path("usr/share/xkeyboard-config-2")
LIMIT = 32 << 20


def destination(path, part, link, targets):
    if part == XKB and part != path and link == "/" + str(KEYMAP):
        target = KEYMAP / path.relative_to(XKB)
    elif part == path and path.is_relative_to("usr/lib") and "/" not in link and link not in (".", ".."):
        target = path.with_name(link)
    else:
        raise ValueError("Unexpected package link")
    if target not in targets:
        raise ValueError("Unrecognized package target")
    return target


def version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def entry(root_fd, path, targets):
    device = os.fstat(root_fd).st_dev
    fd = root_fd
    with ExitStack() as stack:
        for index, name in enumerate(path.parts, 1):
            try:
                fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                yield None
                return
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if info.st_dev != device:
                raise ValueError("Package path crossed a filesystem")
            if stat.S_ISLNK(info.st_mode):
                part = Path(*path.parts[:index])
                target = destination(path, part, os.readlink("", dir_fd=fd), targets)
                with entry(root_fd, target, ()) as result:
                    yield result
                return
            if index < len(path.parts) and not stat.S_ISDIR(info.st_mode):
                raise ValueError("Invalid package directory")
        if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
            raise ValueError("Unexpected package file type or size")
        yield fd, path, version(info)


def digest(fd, size):
    result = hashlib.sha256()
    with open(f"/proc/self/fd/{fd}", "rb", buffering=0) as source:
        remaining = size
        while remaining:
            block = source.read(min(remaining, 256 << 10))
            if not block:
                raise ValueError("Short package read")
            result.update(block)
            remaining -= len(block)
    return result.hexdigest()


def measure(root_fd, path, targets=()):
    if (len(path.parts) < 3 or path.parts[0] != "usr" or path.parts[1] not in ("bin", "lib", "share")
            or ".." in path.parts):
        raise ValueError("Invalid package path")
    try:
        with entry(root_fd, path, targets) as opened:
            if opened is None:
                return None
            fd, actual, before = opened
            size = before[2]
            checksum = digest(fd, size)
            with entry(root_fd, path, targets) as current:
                if current is None or current[1:] != (actual, before):
                    raise ValueError("Package file changed during inspection")
            return size, checksum, actual
    except OSError as error:
        raise ValueError("Cannot read package file") from error
