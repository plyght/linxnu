import contextlib
import os
import re
import select
import socket
import stat
import struct
import threading
import time

from applications import fork_connection
from session import filesystem_request
from wayland_export import export_target, exportable_path

_LIMIT = 64 << 20
_PENDING = 4
_WAIT = 60
_HEADER = struct.Struct("<cI")
_DIRECTORY = 0o40000
_READ = 0o100000 | 0o4000


def _require(ok):
    if not ok:
        raise ValueError("Unavailable Linux file for Finder")


def _home(channel, identity):
    _require(identity is not None)
    uid, gid = identity
    actual = tuple(filesystem_request(channel, nr)[0] for nr in range(174, 178))
    _require(1000 <= uid <= 60000 and actual == (uid, uid, gid, gid))
    status, user = filesystem_request(channel, 0x10001, uid, limit=33)
    size, path = filesystem_request(channel, 17, 0, 128, limit=128)
    _require(not status and re.fullmatch(rb"[a-z_][a-z_0-9-]{0,31}\0", user))
    _require(size == len(path) and path == b"/home/" + user)
    return path[:-1]


def _info(channel, fd):
    status, data = filesystem_request(channel, 80, fd, limit=128)
    _require(not status and len(data) == 128)
    return data


def _version(channel, fd, uid):
    info = _info(channel, fd)
    mode, links, owner = struct.unpack_from("<III", info, 16)
    size, = struct.unpack_from("<Q", info, 48)
    _require(stat.S_ISREG(mode) and links == 1 and owner == uid and size <= _LIMIT)
    return size, info[:32], info[88:120]


def _pin(channel, home, uid, path):
    exportable_path(path, home)
    parts = path[len(home) + 1:].split(b"/")
    parent, device = -100, None
    with contextlib.ExitStack() as stack:
        for part in (b".", *parts[:-1]):
            parent, _ = filesystem_request(channel, 56, parent, _READ | _DIRECTORY, body=part + b"\0")
            _require(parent >= 0)
            stack.callback(filesystem_request, channel, 57, parent)
            info = _info(channel, parent)
            mode, _, owner = struct.unpack_from("<III", info, 16)
            _require(stat.S_ISDIR(mode) and owner == uid and not mode & 0o022)
            _require(device is None or device == info[:8])
            device = info[:8]
        fd, _ = filesystem_request(channel, 56, parent, _READ, body=parts[-1] + b"\0")
        _require(fd >= 0)
        version = _version(channel, fd, uid)
        _require(device == version[1][:8])
        return fd, version


class _Transfer:
    def __init__(self, source, home, uid, path):
        self.uid = uid
        self.channel = fork_connection(source)
        try:
            self.fd, self.version = _pin(self.channel, home, uid, path)
        except BaseException:
            self.channel.close()
            raise
        self.until = time.monotonic() + _WAIT
        self.dropped = False
        self.stream = None
        self.worker = None

    def _send(self):
        with self.stream, self.channel:
            try:
                _require(self.version == _version(self.channel, self.fd, self.uid))
                remaining = self.version[0]
                self.stream.settimeout(5)
                self.stream.sendall(struct.pack("<Q", remaining))
                while remaining:
                    amount = min(remaining, 32768)
                    count, data = filesystem_request(self.channel, 63, self.fd, amount, limit=amount)
                    _require(count == len(data) and count > 0)
                    self.stream.sendall(data)
                    remaining -= count
                _require(self.version == _version(self.channel, self.fd, self.uid))
                self.stream.sendall(b"D")
            except (OSError, ValueError):
                pass

    def start(self):
        if self.dropped and self.stream is not None and self.worker is None:
            self.until = time.monotonic() + 30
            self.worker = threading.Thread(target=self._send, daemon=True)
            self.worker.start()

    def expired(self, now):
        return now >= self.until or (self.worker is not None and not self.worker.is_alive())

    def close(self):
        if self.worker is not None:
            for sock in (self.channel, self.stream):
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
            self.worker.join()
        else:
            self.channel.close()
            if self.stream is not None:
                self.stream.close()


def _notice(listener):
    packet, fds, flags, _ = socket.recv_fds(listener, _HEADER.size + 1, 2)
    try:
        if len(packet) != _HEADER.size or flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC):
            return None
        kind, gesture = _HEADER.unpack(packet)
        if gesture and not fds and kind in (b"A", b"C"):
            return kind, gesture, None
        if gesture and len(fds) == 1 and kind == b"P":
            stream = socket.socket(fileno=fds[0])
            fds.clear()
            try:
                os.set_inheritable(stream.fileno(), False)
                _require(stream.family == socket.AF_UNIX and stream.type == socket.SOCK_STREAM)
                _require(not stream.getsockname() and not stream.getpeername())
            except (OSError, ValueError):
                stream.close()
                return None
            return kind, gesture, stream
    except OSError:
        return None
    finally:
        for fd in fds:
            os.close(fd)
    return None


def _serve(target, listener, source, home, uid, stop):
    pending = {}
    latest = 0

    def cancel(gesture):
        target.cancel(gesture)
        if gesture in pending:
            pending.pop(gesture).close()

    try:
        while True:
            now = time.monotonic()
            for gesture, transfer in list(pending.items()):
                if transfer.expired(now):
                    cancel(gesture)
            delay = min((max(0, t.until - now) for t in pending.values()), default=None)
            readable = select.select([listener, target, stop], [], [], delay)[0]
            if stop in readable:
                return
            if target in readable:
                event = target.poll()
                if event and event.kind == "closed":
                    return
                if event and event.gesture == latest and latest:
                    if event.kind == "ready" and latest not in pending and len(pending) < _PENDING:
                        try:
                            pending[latest] = _Transfer(source, home, uid, event.path)
                            packet = _HEADER.pack(b"R", latest) + event.path.rsplit(b"/", 1)[-1]
                            _require(listener.send(packet, socket.MSG_DONTWAIT) == len(packet))
                        except (OSError, RuntimeError, ValueError):
                            cancel(latest)
                    elif event.kind == "drop" and latest in pending:
                        pending[latest].dropped = True
                        pending[latest].start()
                    else:
                        cancel(latest)
            if listener not in readable:
                continue
            notice = _notice(listener)
            if not notice:
                continue
            kind, gesture, stream = notice
            if kind == b"A" and gesture > latest:
                if latest and (latest not in pending or not pending[latest].dropped):
                    cancel(latest)
                latest = gesture
                if len(pending) < _PENDING:
                    target.arm(gesture)
            elif kind == b"C":
                cancel(gesture)
            elif stream is not None:
                transfer = pending.get(gesture)
                if transfer is None or transfer.stream is not None or transfer.expired(time.monotonic()):
                    stream.close()
                else:
                    transfer.stream = stream
                    transfer.start()
    finally:
        for transfer in pending.values():
            transfer.close()


@contextlib.contextmanager
def export_channel(enabled):
    if not enabled:
        yield None, None
        return
    listener, sender = socket.socketpair(type=socket.SOCK_DGRAM)
    with listener, sender:
        yield listener, sender


@contextlib.contextmanager
def exports(session, source, identity, listener):
    if listener is None:
        yield
        return
    with fork_connection(source) as channel:
        home = _home(channel, identity)
        stop, signal = socket.socketpair()
        with stop, signal, export_target(session, home) as target:
            worker = threading.Thread(target=_serve, args=(target, listener, channel, home, identity[0], stop),
                                      daemon=True)
            worker.start()
            try:
                yield
            finally:
                signal.close()
                worker.join()
