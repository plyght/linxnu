import contextlib
import fcntl
import os
import select
import socket
import stat
import struct
import threading
import time
from collections import deque
from itertools import count


_MIMES = (b"text/plain;charset=utf-8", b"text/plain")
_MANAGERS = (b"ext_data_control_manager_v1", b"zwlr_data_control_manager_v1")
_LIMIT = 65536
_TIMEOUT = 5


def _text(data):
    if not isinstance(data, bytes) or not 0 < len(data) <= _LIMIT or b"\0" in data:
        raise ValueError("Expected nonempty plain text up to 65536 bytes")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Expected UTF-8 text") from None
    return data


def _check(valid):
    if not valid:
        raise ValueError("Invalid Wayland text event")


def _string(data):
    size = len(data) + 1
    return struct.pack("<I", size) + data + b"\0" * (1 + (-size % 4))


def _message(sender, opcode, *args):
    body = b"".join(arg if isinstance(arg, bytes) else struct.pack("<I", arg) for arg in args)
    return struct.pack("<II", sender, ((len(body) + 8) << 16) | opcode) + body


def _word(data):
    _check(len(data) == 4)
    return int.from_bytes(data, "little")


def _parse_string(data):
    size = _word(data[:4])
    _check(size > 0 and len(data) == 4 + size + (-size % 4))
    _check(data[3 + size] == 0 and b"\0" not in data[4:3 + size])
    return data[4:3 + size]


def _pipe_identity(fd):
    info = os.fstat(fd)
    _check(stat.S_ISFIFO(info.st_mode) and fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_WRONLY)
    return info.st_dev, info.st_rdev, info.st_nlink, info.st_uid


class _Selection:
    def __init__(self, display):
        self.display = display
        self.display.settimeout(_TIMEOUT)
        self.condition = threading.Condition()
        self.operation = threading.Lock()
        self.connected = True
        self.globals = {}
        self.seat = self.manager = self.device = None
        self.ids = count(3)
        self.callback = None
        self.pending = {}
        self.current = None
        self.sources = set()
        self.source = self.data = None
        self.fds = deque()
        self.writers = {}
        reader, writer = os.pipe()
        try:
            self.pipe = _pipe_identity(writer)
        finally:
            os.close(reader)
            os.close(writer)

    def _sync(self, prefix=b""):
        if not self.connected:
            raise OSError("Wayland text connection closed")
        self.callback = next(self.ids)
        try:
            self.display.sendall(prefix + _message(1, 0, self.callback))
            if not self.condition.wait_for(lambda: not self.connected or self.callback is None, _TIMEOUT):
                raise TimeoutError("Wayland text request timed out")
            if not self.connected:
                raise OSError("Wayland text connection closed")
        except OSError:
            self.connected = False
            with contextlib.suppress(OSError):
                self.display.shutdown(socket.SHUT_RDWR)
            raise

    def bind(self):
        with self.condition:
            self._sync(_message(1, 1, 2))
            manager = next((name for name in _MANAGERS if name in self.globals), None)
            if manager is None or b"wl_seat" not in self.globals:
                raise ValueError("Wayland text transfer unavailable")
            self.seat, self.manager, self.device = next(self.ids), next(self.ids), next(self.ids)
            self._sync(_message(2, 0, self.globals[b"wl_seat"], _string(b"wl_seat"), 1, self.seat) +
                       _message(2, 0, self.globals[manager], _string(manager), 1, self.manager) +
                       _message(self.manager, 1, self.device, self.seat))

    def offer(self, data: bytes):
        _text(data)
        with self.operation, self.condition:
            if not self.connected:
                raise OSError("Wayland text connection closed")
            if len(self.sources) >= 8:
                raise OSError("Too many pending Wayland text sources")
            source = next(self.ids)
            self.sources.add(source)
            self.source, self.data = source, data
            self._sync(_message(self.manager, 0, source) +
                       b"".join(_message(source, 0, _string(mime)) for mime in _MIMES) +
                       _message(self.device, 0, source))
            if self.source != source:
                raise OSError("Wayland text offer cancelled")

    def read(self) -> bytes:
        with self.operation:
            reader, writer = os.pipe()
            try:
                try:
                    os.set_blocking(writer, False)
                    with self.condition:
                        self._sync()
                        current = self.current
                        if not current or not current[1]:
                            raise ValueError("No plain text selection available")
                        request = _message(current[0], 0, _string(current[1]))
                        size = socket.send_fds(self.display, [request], [writer])
                        if size < 1:
                            raise OSError("Wayland text request failed")
                        self.display.sendall(request[size:])
                finally:
                    os.close(writer)
                os.set_blocking(reader, False)
                data = bytearray()
                deadline = time.monotonic() + _TIMEOUT
                while len(data) <= _LIMIT:
                    if not self.connected or current is not self.current:
                        raise OSError("Wayland selection changed")
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise TimeoutError("Wayland text transfer timed out")
                    if select.select([reader], [], [], min(0.1, left))[0]:
                        chunk = os.read(reader, _LIMIT + 1 - len(data))
                        if not chunk:
                            break
                        data.extend(chunk)
                with self.condition:
                    self._sync()
                    if current is not self.current:
                        raise OSError("Wayland selection changed")
                return _text(bytes(data))
            finally:
                os.close(reader)

    def _event(self, sender, opcode, body):
        if (sender == 1 and opcode == 1) or (sender == self.seat and opcode == 0):
            _word(body)
        elif sender == self.callback and opcode == 0:
            _word(body)
            self.callback = None
            self.condition.notify_all()
        elif sender == 2 and opcode == 0:
            name, version = _word(body[:4]), _word(body[-4:])
            interface = _parse_string(body[4:-4])
            if interface in (*_MANAGERS, b"wl_seat") and version:
                self.globals.setdefault(interface, name)
        elif sender == 2 and opcode == 1:
            _check(_word(body) not in self.globals.values())
        elif sender == self.device and opcode == 0:
            oid = _word(body)
            _check(oid >= 0xff000000 and oid not in self.pending and len(self.pending) < 8)
            _check(not self.current or self.current[0] != oid)
            self.pending[oid] = None
        elif sender in self.pending and opcode == 0:
            mime = _parse_string(body)
            if mime == _MIMES[0] or (mime == _MIMES[1] and not self.pending[sender]):
                self.pending[sender] = mime
        elif sender == self.device and opcode in (1, 3):
            oid = _word(body)
            _check(not oid or oid in self.pending)
            selection = (oid, self.pending.pop(oid)) if oid else None
            if opcode == 1:
                selection, self.current = self.current, selection
            if selection:
                self.display.sendall(_message(selection[0], 1))
        elif sender in self.sources and opcode == 1:
            _check(not body)
            self.sources.remove(sender)
            if sender == self.source:
                self.source = self.data = None
            self.display.sendall(_message(sender, 1))
        elif sender in self.sources and opcode == 0:
            mime = _parse_string(body)
            _check(self.fds)
            fd, deadline = self.fds[0]
            if sender == self.source and mime in _MIMES and len(self.writers) < 8:
                os.set_blocking(fd, False)
                self.writers[fd] = (sender, 0, deadline)
            else:
                os.close(fd)
            self.fds.popleft()
        else:
            raise ValueError("Unexpected Wayland text event")

    def _receive(self, buffer):
        chunk, fds, flags, _ = socket.recv_fds(self.display, 16384, 8)
        self.fds.extend((fd, time.monotonic() + _TIMEOUT) for fd in fds)
        _check(chunk and len(self.fds) <= 8 and not flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC))
        for fd in fds:
            os.set_inheritable(fd, False)
            _check(_pipe_identity(fd) == self.pipe)
        buffer.extend(chunk)
        while len(buffer) >= 8:
            sender, header = struct.unpack_from("<II", buffer)
            size = header >> 16
            _check(8 <= size <= 16384 and size % 4 == 0)
            if len(buffer) < size:
                break
            self._event(sender, header & 0xffff, bytes(buffer[8:size]))
            del buffer[:size]

    def run(self):
        buffer = bytearray()
        try:
            while self.connected:
                deadlines = [deadline for _, _, deadline in self.writers.values()]
                if self.fds:
                    deadlines.append(self.fds[0][1])
                wait = max(0, min(deadlines) - time.monotonic()) if deadlines else None
                readable, writable, _ = select.select([self.display], self.writers, [], wait)
                with self.condition:
                    if self.fds:
                        _check(time.monotonic() < self.fds[0][1])
                    if readable:
                        self._receive(buffer)
                    for fd, (source, offset, deadline) in list(self.writers.items()):
                        if source == self.source and time.monotonic() < deadline:
                            if fd not in writable:
                                continue
                            try:
                                offset += os.write(fd, self.data[offset:])
                                if offset < len(self.data):
                                    self.writers[fd] = source, offset, deadline
                                    continue
                            except BlockingIOError:
                                continue
                            except OSError:
                                pass
                        os.close(fd)
                        del self.writers[fd]
        except (OSError, ValueError):
            pass
        finally:
            with self.condition:
                self.connected = False
                self.source = self.data = None
                self.condition.notify_all()
            with contextlib.suppress(OSError):
                self.display.shutdown(socket.SHUT_RDWR)
            for fd, _ in self.fds:
                os.close(fd)
            for fd in self.writers:
                os.close(fd)


@contextlib.contextmanager
def text_selection(session):
    display, allocator = session.wayland()
    with display, allocator:
        selection = _Selection(display)
        worker = threading.Thread(target=selection.run, daemon=True)
        worker.start()
        try:
            selection.bind()
            yield selection
        finally:
            with contextlib.suppress(OSError):
                display.shutdown(socket.SHUT_RDWR)
            worker.join(_TIMEOUT + 1)
