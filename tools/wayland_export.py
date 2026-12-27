import contextlib
import os
import re
import select
import socket
import stat
import struct
import threading
import time
import unicodedata
from typing import NamedTuple
from urllib.parse import unquote_to_bytes

from wayland_text import _message, _parse_string, _string, _word


_MIME = b"text/uri-list"
_COPY = 1
_WIDTH, _HEIGHT = 96, 72
_LIMIT = 16384
_TIMEOUT = 5
_DISPLAY, _REGISTRY, _INITIAL = 1, 2, 3
_COMPOSITOR, _SHM, _SHELL, _SEAT, _MANAGER = 4, 5, 6, 7, 8
_SURFACE, _LAYER, _DEVICE, _POOL = 9, 10, 11, 12
_BUFFER, _IDLE, _EMPTY, _MAPPED, _BARRIER = 13, 14, 15, 16, 17
_INTERFACES = {
    b"wl_compositor": (_COMPOSITOR, 4),
    b"wl_shm": (_SHM, 1),
    b"zwlr_layer_shell_v1": (_SHELL, 1),
    b"wl_seat": (_SEAT, 1),
    b"wl_data_device_manager": (_MANAGER, 3),
}


class ExportEvent(NamedTuple):
    kind: str
    gesture: int
    path: bytes = b""


def _require(valid):
    if not valid:
        raise ValueError("Invalid Wayland file drag")


def _home(home):
    _require(isinstance(home, bytes) and re.fullmatch(rb"/home/[a-z_][a-z_0-9-]{0,31}", home))
    return home


def file_path(data, home):
    _require(isinstance(data, bytes) and 0 < len(data) <= _LIMIT)
    line = data.removesuffix(b"\n")
    if line != data:
        line = line.removesuffix(b"\r")
    _require(re.fullmatch(rb"file:///(?:[a-zA-Z0-9._~!$&'()*+,;=@/-]|%[a-fA-F0-9]{2})+", line))
    _require(not re.search(rb"%2[fF]", line))
    return exportable_path(unquote_to_bytes(line[7:]), home)


def exportable_path(path, home):
    _require(isinstance(path, bytes))
    _require(len(path) < 4096 and path.startswith(_home(home) + b"/"))
    parts = path[len(home) + 1:].split(b"/")
    _require(len(parts) <= 32 and all(0 < len(p) <= 255 and not p.startswith(b".") for p in parts))
    _require(all(ch not in "\\:" and unicodedata.category(ch) not in ("Cc", "Cf", "Zl", "Zp")
                 for ch in path.decode("utf-8")))
    return path


def _pixels():
    pixels = bytearray()
    for y in range(_HEIGHT):
        for x in range(_WIDTH):
            u, v = x - _WIDTH // 2, y - _HEIGHT // 2
            corner = max(0, abs(u) - 29) ** 2 + max(0, abs(v) - 17) ** 2
            if corner > 169:
                pixels.extend(bytes(4))
                continue
            arrow = (abs(v) < 2 and -11 <= u <= 23) or (abs(abs(v) + u - 23) <= 2 and u >= 11)
            frame = (15 <= abs(v) <= 17 and -21 <= u <= 7) or (-21 <= u <= -19 and abs(v) <= 17)
            edge = 5 <= u <= 7 and 9 <= abs(v) < 15
            pixels.extend(b"\xff\xff\xff\xff" if arrow or frame or edge else b"\xcb\x6c\x20\xff")
    return pixels


def _send_fd(display, message, fd):
    size = socket.send_fds(display, [message], [fd])
    _require(size > 0)
    display.sendall(message[size:])


class _Target:
    def __init__(self, display, home, parent, worker):
        self.display = display
        self.home = home
        self.parent = parent
        self.worker = worker
        self.lock = threading.Lock()
        self.last = self.armed = self.visible = self.enabled = self.barrier = 0
        self.pending = None
        self.closed = False
        self.globals = {}
        self.buffer = bytearray()
        self.synced = 0
        self.configured = False
        self.offers = {}
        self.offer = self.gesture = 0
        self.reader = self.deadline = None
        self.uri = bytearray()
        self.path = b""
        self.ready = False

    def fileno(self):
        return self.parent.fileno()

    def _notify(self, event):
        if self.pending is None:
            self.worker.send(b"E")
        self.pending = event

    def _take(self):
        event = self.pending
        if event is not None:
            self.parent.recv(1)
            self.pending = None
        return event

    def poll(self):
        with self.lock:
            return self._take()

    def _wake(self):
        with contextlib.suppress(BlockingIOError):
            self.parent.send(b"W")

    def arm(self, gesture):
        with self.lock:
            _require(not self.closed and type(gesture) is int and self.last < gesture < 1 << 64)
            self._take()
            self.last = self.armed = gesture
            self._wake()

    def cancel(self, gesture):
        with self.lock:
            if self.pending and self.pending.kind != "closed" and self.pending.gesture == gesture:
                self._take()
            if gesture and self.armed == gesture:
                self.armed = 0
                self._wake()

    def _publish(self, kind):
        with self.lock:
            if self.gesture and self.armed == self.gesture:
                if kind == "drop" and self.pending is not None:
                    kind = "cancel"
                self._notify(ExportEvent(kind, self.gesture, self.path if kind == "ready" else b""))
                if kind != "ready":
                    self.armed = 0
                return kind != "cancel"
            return False

    def _wait(self, ready):
        end = time.monotonic() + _TIMEOUT
        while not ready():
            left = end - time.monotonic()
            if left <= 0 or not select.select([self.display], [], [], left)[0]:
                raise TimeoutError("Wayland file target unavailable")
            self._receive()

    def bind(self, allocator):
        self.display.settimeout(_TIMEOUT)
        allocator.settimeout(_TIMEOUT)
        self.display.sendall(_message(_DISPLAY, 1, _REGISTRY) + _message(_DISPLAY, 0, _INITIAL))
        self._wait(lambda: self.synced == _INITIAL)
        _require(self.globals.keys() == _INTERFACES.keys())
        for name, (oid, version) in _INTERFACES.items():
            self.display.sendall(_message(_REGISTRY, 0, self.globals[name], _string(name), version, oid))
        self.display.sendall(_message(_COMPOSITOR, 0, _SURFACE) +
                             _message(_SHELL, 0, _LAYER, _SURFACE, 0, 3, _string(b"linxnu-export")) +
                             _message(_LAYER, 0, _WIDTH, _HEIGHT) + _message(_LAYER, 1, 9) +
                             _message(_LAYER, 2, 0xffffffff) + _message(_SURFACE, 6) +
                             _message(_MANAGER, 1, _DEVICE, _SEAT))
        self._wait(lambda: self.configured)
        pixels = _pixels()
        offset = len(pixels)
        pixels.extend(bytes(offset))
        allocator.sendall(struct.pack("<I", len(pixels)))
        tag, fds, flags, _ = socket.recv_fds(allocator, 1, 2)
        try:
            _require(tag == b"P" and len(fds) == 1 and not flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC))
            fd = fds[0]
            os.set_inheritable(fd, False)
            info = os.fstat(fd)
            _require(stat.S_ISREG(info.st_mode) and not info.st_nlink and info.st_uid == os.geteuid())
            _require(info.st_size == len(pixels))
            _require(os.pwrite(fd, pixels, 0) == len(pixels))
            _send_fd(self.display, _message(_SHM, 0, _POOL, len(pixels)), fd)
        finally:
            for fd in fds:
                os.close(fd)
        self.display.sendall(_message(_POOL, 0, _BUFFER, 0, _WIDTH, _HEIGHT, _WIDTH * 4, 0) +
                             _message(_POOL, 0, _IDLE, offset, _WIDTH, _HEIGHT, _WIDTH * 4, 0) +
                             _message(_POOL, 1) + _message(_COMPOSITOR, 1, _EMPTY) + self._present(False) +
                             _message(_DISPLAY, 0, _MAPPED))
        self._wait(lambda: self.synced == _MAPPED)

    def _present(self, visible):
        return (_message(_SURFACE, 5, 0 if visible else _EMPTY) +
                _message(_SURFACE, 1, _BUFFER if visible else _IDLE, 0, 0) +
                _message(_SURFACE, 2, 0, 0, _WIDTH, _HEIGHT) + _message(_SURFACE, 6))

    def _update(self):
        with self.lock:
            armed = self.armed
        if self.gesture and self.gesture != armed:
            self._reject()
        if self.visible != armed:
            if bool(self.visible) != bool(armed):
                self.display.sendall(self._present(bool(armed)))
            self.visible = armed
            self.enabled = 0
        if armed and self.enabled != armed and not self.barrier:
            self.barrier = armed
            self.display.sendall(_message(_DISPLAY, 0, _BARRIER))

    def _close_reader(self):
        if self.reader is not None:
            os.close(self.reader)
            self.reader = None
        self.uri.clear()

    def _reject(self):
        self._close_reader()
        self.deadline = None
        self._publish("cancel")
        self.display.sendall(_message(self.offer, 0, self.serial, 0) + _message(self.offer, 4, 0, 0))
        self.path = b""
        self.gesture = 0
        self.ready = False

    def _enter(self, body):
        _require(len(body) == 20 and not self.offer)
        self.serial, surface, _, _, offer = struct.unpack("<IIiiI", body)
        _require(surface == _SURFACE and (not offer or offer in self.offers))
        if not offer:
            return
        self.offer = offer
        with self.lock:
            self.gesture = self.armed if self.enabled == self.armed else 0
        mime, actions = self.offers[offer]
        if not self.gesture or not mime or not actions & _COPY:
            self._reject()
            return
        self.reader, writer = os.pipe()
        try:
            os.set_blocking(self.reader, False)
            os.set_blocking(writer, False)
            _send_fd(self.display, _message(offer, 1, _string(_MIME)), writer)
        finally:
            os.close(writer)
        self.deadline = time.monotonic() + _TIMEOUT

    def _read(self):
        try:
            chunk = os.read(self.reader, _LIMIT + 1 - len(self.uri))
        except BlockingIOError:
            return
        if chunk:
            self.uri.extend(chunk)
            if len(self.uri) > _LIMIT:
                self._reject()
            return
        try:
            self.path = file_path(bytes(self.uri), self.home)
        except ValueError:
            self._reject()
            return
        self._close_reader()
        self.display.sendall(_message(self.offer, 4, _COPY, _COPY) +
                             _message(self.offer, 0, self.serial, _string(_MIME)))

    def _leave(self, drop):
        if not self.offer:
            return
        self._close_reader()
        prefix = b""
        if drop and self.ready and self._publish("drop"):
            prefix = _message(self.offer, 3)
        else:
            self._publish("cancel")
        self.display.sendall(prefix + _message(self.offer, 2))
        del self.offers[self.offer]
        self.offer = self.gesture = 0
        self.ready = False
        self.deadline = None
        self.path = b""

    def _device(self, opcode, body):
        if opcode == 0:
            oid = _word(body)
            _require(oid >= 0xff000000 and oid not in self.offers and len(self.offers) < 8)
            self.offers[oid] = [False, 0]
        elif opcode == 1:
            self._enter(body)
        elif opcode in (2, 4):
            _require(not body)
            self._leave(opcode == 4)
        elif opcode == 3:
            _require(len(body) == 12)
        elif opcode == 5:
            oid = _word(body)
            if oid:
                _require(oid in self.offers and oid != self.offer)
                del self.offers[oid]
                self.display.sendall(_message(oid, 2))
        else:
            raise ValueError("Unexpected Wayland device event")

    def _event(self, sender, opcode, body):
        if sender == _REGISTRY and opcode == 0:
            name = _parse_string(body[4:-4])
            if name in _INTERFACES and _word(body[-4:]) >= _INTERFACES[name][1]:
                self.globals.setdefault(name, _word(body[:4]))
        elif sender == _REGISTRY and opcode == 1:
            _require(_word(body) not in self.globals.values())
        elif sender in (_INITIAL, _MAPPED) and opcode == 0:
            _word(body)
            self.synced = sender
        elif sender == _BARRIER and opcode == 0:
            _word(body)
            if self.barrier == self.visible:
                self.enabled = self.barrier
        elif sender == _DISPLAY and opcode == 1:
            if _word(body) == _BARRIER:
                self.barrier = 0
        elif sender in (_SHM, _SEAT) and opcode == 0:
            _word(body)
        elif sender == _LAYER and opcode == 0:
            _require(len(body) == 12)
            self.display.sendall(_message(_LAYER, 6, _word(body[:4])))
            self.configured = True
        elif sender == _SURFACE and opcode in (0, 1):
            _word(body)
        elif sender in (_BUFFER, _IDLE) and opcode == 0:
            _require(not body)
        elif sender == _DEVICE:
            self._device(opcode, body)
        elif sender in self.offers and opcode == 0:
            if _parse_string(body) == _MIME:
                self.offers[sender][0] = True
        elif sender in self.offers and opcode == 1:
            self.offers[sender][1] = _word(body)
            if sender == self.offer and self.gesture and not self.offers[sender][1] & _COPY:
                self._reject()
        elif sender in self.offers and opcode == 2:
            action = _word(body)
            if sender == self.offer and self.path:
                if action != _COPY:
                    self._reject()
                elif not self.ready:
                    self.ready = self._publish("ready")
                    self.deadline = time.monotonic() + 30
        else:
            raise ValueError("Unexpected Wayland export event")

    def _receive(self):
        data, fds, flags, _ = socket.recv_fds(self.display, 16384, 4)
        for fd in fds:
            os.close(fd)
        _require(data and not fds and not flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC))
        self.buffer.extend(data)
        while len(self.buffer) >= 8:
            sender, opcode, size = struct.unpack_from("<IHH", self.buffer)
            _require(8 <= size <= 16384 and size % 4 == 0)
            if len(self.buffer) < size:
                break
            self._event(sender, opcode, bytes(self.buffer[8:size]))
            del self.buffer[:size]

    def run(self):
        try:
            while True:
                self._update()
                readers = [self.display, self.worker]
                if self.reader is not None:
                    readers.append(self.reader)
                wait = None if self.deadline is None else max(0, self.deadline - time.monotonic())
                active, _, _ = select.select(readers, [], [], wait)
                if self.worker in active:
                    _require(self.worker.recv(4096))
                    self._update()
                if self.deadline is not None and time.monotonic() >= self.deadline:
                    self._reject()
                if self.display in active:
                    self._receive()
                if self.reader is not None and self.reader in active:
                    self._read()
        except (OSError, ValueError):
            pass
        finally:
            self._close_reader()
            with self.lock:
                self.closed = True
                self._notify(ExportEvent("closed", self.armed))
                self.armed = 0


@contextlib.contextmanager
def export_target(session, home):
    _home(home)
    display, allocator = session.wayland()
    with display, allocator:
        parent, worker = socket.socketpair()
        with parent, worker:
            parent.setblocking(False)
            worker.setblocking(False)
            target = _Target(display, home, parent, worker)
            target.bind(allocator)
            thread = threading.Thread(target=target.run, daemon=True)
            thread.start()
            try:
                yield target
            finally:
                with contextlib.suppress(OSError):
                    display.shutdown(socket.SHUT_RDWR)
                thread.join(_TIMEOUT + 1)
