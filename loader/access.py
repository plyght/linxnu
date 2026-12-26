import contextlib
import fcntl
import os
import socket
import stat
import subprocess
import sys
from pathlib import Path

from session import launch, selection_bytes

AUTHOPEN = "/usr/libexec/authopen"


def unprivileged():
    return os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid()


def interactive():
    return (sys.platform == "darwin" and unprivileged() and sys.stdin.isatty() and sys.stderr.isatty() and
            os.tcgetpgrp(sys.stdin.fileno()) == os.getpgrp())


@contextlib.contextmanager
def received(channel, expected, *, writable=False):
    _, files, flags, _ = socket.recv_fds(channel, 64, 2)
    try:
        if len(files) != 1 or files[0] < 3 or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
            raise ValueError("Expected one descriptor")
        fd = files[0]
        os.set_inheritable(fd, False)
        current = os.fstat(fd)
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        mask = os.O_ACCMODE | os.O_APPEND | (os.O_SYNC if writable else 0)
        mode = os.O_RDWR | os.O_SYNC if writable else os.O_RDONLY
        if (not os.path.samestat(current, expected) or current.st_rdev != expected.st_rdev or
                flags & mask != mode or channel.recv(1)):
            raise ValueError("Wrong file or access mode")
        yield fd
    finally:
        for fd in files:
            os.close(fd)


@contextlib.contextmanager
def open_partition(selection, node, authorize, *, writable=False):
    selection_bytes(selection)
    path = Path("/dev", selection[2])
    if (sys.platform != "darwin" or not unprivileged() or not stat.S_ISBLK(node.st_mode) or
            not os.path.samestat(path.lstat(), node)):
        raise ValueError("Invalid partition selection")
    flags = os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_RDWR | os.O_SYNC if writable else os.O_RDONLY)
    fd = None
    if not authorize or writable:
        try:
            fd = os.open(path, flags | os.O_CLOEXEC)
        except PermissionError:
            if not authorize:
                raise
    if fd is not None:
        try:
            yield fd
        finally:
            os.close(fd)
        return
    if not interactive() or not os.access(AUTHOPEN, os.X_OK):
        raise PermissionError("System authorization unavailable")
    options = ["-o", str(flags)] if writable else []
    local, remote = socket.socketpair()
    with local, remote:
        with launch([AUTHOPEN, "-stdoutpipe", *options, str(path)], stdin=subprocess.DEVNULL, stdout=remote,
                    stderr=subprocess.DEVNULL, cwd="/", env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}) as process:
            remote.close()
            try:
                status = process.wait(timeout=120)
            except subprocess.TimeoutExpired as error:
                raise PermissionError("Partition authorization timed out") from error
            if status:
                raise PermissionError("Partition authorization unavailable")
        local.settimeout(2)
        with received(local, node, writable=writable) as fd:
            yield fd
