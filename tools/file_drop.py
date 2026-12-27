import contextlib
import fcntl
import os
import select
import socket
import stat
import struct
import threading

from applications import fork_connection
from home_files import FileError, Home, READ, name_bytes, require
from pond_settings import CREAT, EXCL, NOREPLACE
from session import filesystem_request

_HEADER = struct.Struct("<cI")
_LIMIT = 64 << 20


def _version(fd):
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    require(flags & (os.O_ACCMODE | getattr(os, "O_PATH", 0)) == os.O_RDONLY)
    info = os.fstat(fd)
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1)
    require(0 <= info.st_size <= _LIMIT)
    return info.st_size, info.st_dev, info.st_ino, info.st_mode, info.st_gid, info.st_mtime_ns, info.st_ctime_ns


class _Drop:
    def __init__(self, home, stop):
        self.home = home
        self.stop = stop
        self.failure = b"E"

    def active(self):
        require(not select.select([self.stop], [], [], 0)[0])

    def chunks(self, source, size):
        for offset in range(0, size, 32768):
            self.active()
            length = min(size - offset, 32768)
            chunk = os.pread(source, length, offset)
            require(len(chunk) == length)
            yield offset, chunk

    def stage(self, source, version, created, fd):
        home = self.home
        require(home.editable(fd, created) and created.size == 0 and stat.S_IMODE(created.mode) == 0o600)
        home.lock(fd)
        for offset, chunk in self.chunks(source, version[0]):
            require(home.call(68, fd, 0, offset, body=chunk) == len(chunk))
        home.call(82, fd)
        staged = home.info(fd)
        require(staged[:6] == created[:6] and staged.size == version[0] and home.editable(fd, staged))
        for offset, chunk in self.chunks(source, version[0]):
            require(home.call(67, fd, len(chunk), offset, limit=len(chunk)) == chunk)
        return staged

    def publish(self, source, name):
        label = name_bytes(name)
        version = _version(source)
        home = self.home
        with home.folder([]) as (parent, _, writable):
            require(writable)
            status, _ = filesystem_request(home.channel, 79, parent, 0x100, body=label, limit=128)
            if status == 0:
                return b"C"
            require(status == -2)
            self.active()
            temp = b".linxnu-" + os.urandom(16).hex().encode("ascii") + b"\0"
            with home.open(parent, temp, READ | CREAT | EXCL | 2, 0o600) as fd:
                self.failure = b"F"
                created = home.info(fd)
                moved = False
                try:
                    staged = self.stage(source, version, created, fd)
                    home.confirm()
                    require(_version(source) == version and home.info(fd) == home.lookup(parent, temp) == staged)
                    self.active()
                    status, _ = filesystem_request(home.channel, 276, parent, parent, NOREPLACE, body=temp + label)
                    if status == -17:
                        return b"C"
                    require(status == 0)
                    moved = True
                    home.call(82, parent)
                    home.confirm()
                    saved = home.info(fd)
                    require(saved[:-1] == staged[:-1] and home.lookup(parent, label) == saved)
                    require(_version(source) == version)
                finally:
                    if not moved:
                        current = home.lookup(parent, temp)
                        require(current == home.info(fd) and current[:2] == created[:2] and current.links == 1)
                        home.call(35, parent, body=temp)
                        home.call(82, parent)
                        self.failure = b"E"
        return b"S"


def _receive(listener, home, stop):
    drop = _Drop(home, stop)
    packet, fds, flags, _ = socket.recv_fds(listener, _HEADER.size + 256, 2)
    try:
        if len(packet) < _HEADER.size:
            return None
        kind, number = _HEADER.unpack_from(packet)
        require(kind == b"I" and number and len(fds) == 1 and not flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC))
        os.set_inheritable(fds[0], False)
        status = drop.publish(fds[0], packet[_HEADER.size:].decode("utf-8"))
    except (FileError, OSError, ValueError):
        status = drop.failure
    finally:
        for fd in fds:
            with contextlib.suppress(OSError):
                os.close(fd)
    return _HEADER.pack(status, number)


def _serve(listener, home, stop):
    with listener, contextlib.suppress(OSError, ValueError):
        while stop not in select.select([listener, stop], [], [])[0]:
            reply = _receive(listener, home, stop)
            if reply and listener.send(reply, socket.MSG_DONTWAIT) != len(reply):
                return


@contextlib.contextmanager
def drops(source, identity, listener, *, writable):
    if listener is None:
        yield
        return
    if writable is not True or identity is None:
        raise ValueError("Finder drops require a writable Linux account")
    if listener.family != socket.AF_UNIX or listener.type != socket.SOCK_DGRAM:
        raise ValueError("Finder drops require a local datagram socket")
    uid, gid = identity
    with fork_connection(source) as channel:
        try:
            home = Home(channel, uid, writable)
            require(home.gid == gid)
            home.confirm()
        except FileError as error:
            raise ValueError("Finder drops require a writable Linux home") from error
        stop, signal = socket.socketpair()
        with stop, signal:
            worker = threading.Thread(target=_serve, args=(listener, home, stop), daemon=True)
            worker.start()
            try:
                yield
            finally:
                signal.close()
                worker.join(5)
                if worker.is_alive():
                    with contextlib.suppress(OSError):
                        channel.shutdown(socket.SHUT_RDWR)
                    worker.join(1)
                    if worker.is_alive():
                        raise RuntimeError("Finder transfer did not finish before shutdown")
