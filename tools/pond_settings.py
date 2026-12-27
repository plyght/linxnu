import concurrent.futures
import contextlib
import json
import os
import re
import socket
import stat
import struct

from applications import fork_connection
from pond_wallpaper import wallpaper
from session import filesystem_request

AT_FDCWD = -100
NONBLOCK, DIRECTORY, NOFOLLOW = 0o4000, 0o40000, 0o100000
CREAT, EXCL = 0o100, 0o200
CLOCK = b"datetime.json\0"
THEMES = ("daylight", "hazel", "wisteria", "north", "unthemed")
FORMAT = re.compile(rb'\s*\{\s*"timeFormat"\s*:\s*"(12|24)"\s*\}\s*')


class Unavailable(Exception):
    pass


class Preferences:
    def __init__(self, channel, uid, writable):
        self.channel = channel
        self.uid = uid
        self.home_mode = None
        self.writable = False
        self.theme = "daylight"
        self.wallpaper = None
        self.clock = "12"
        self.original = None
        self.readable = False
        try:
            status, user = filesystem_request(channel, 0x10001, uid, limit=33)
            size, path = filesystem_request(channel, 17, 0, 128, limit=128)
            if (status or not re.fullmatch(rb"[a-z_][a-z_0-9-]{0,31}\0", user) or
                    size != len(path) or path != b"/home/" + user):
                return
            self.home_mode = self.mount_mode()
            self.writable = writable and self.home_mode == "rw"
            with self.folder(False) as folder:
                if folder is not None:
                    self.wallpaper = wallpaper(channel, uid, folder)
                    with contextlib.suppress(Unavailable, ValueError, RecursionError):
                        data = self.read(folder, b"theme.json\0")
                        if data is not None:
                            theme = json.loads(data[1])
                            if isinstance(theme, dict) and theme.get("theme") in THEMES:
                                self.theme = theme["theme"]
                    self.original = self.read(folder, CLOCK)
                    if self.original is not None:
                        match = FORMAT.fullmatch(self.original[1])
                        if not match:
                            return
                        self.clock = match[1].decode("ascii")
            self.readable = True
        except Unavailable:
            pass

    def request(self, number, *args, body=b"", limit=0, missing=False):
        status, data = filesystem_request(self.channel, number, *args, limit=limit, body=body)
        if status == -2 and missing:
            return None
        if status < 0 or (limit and len(data) != limit):
            raise Unavailable
        return data if limit else status

    def mount_mode(self):
        fd = self.request(56, AT_FDCWD, DIRECTORY | NOFOLLOW | NONBLOCK, body=b".\0")
        try:
            info = self.request(44, fd, limit=120)
        finally:
            self.request(57, fd)
        kind, = struct.unpack_from("<Q", info)
        flags, = struct.unpack_from("<Q", info, 80)
        if kind not in (0xEF53, 0x9123683E):
            raise Unavailable
        return "ro" if flags & 1 else "rw"

    @contextlib.contextmanager
    def folder(self, create):
        with contextlib.ExitStack() as stack:
            flags = DIRECTORY | NOFOLLOW | NONBLOCK
            parent = self.request(56, AT_FDCWD, flags, body=b".\0")
            stack.callback(self.request, 57, parent)
            for part in (b".config\0", b"pond-interface\0"):
                fd = self.request(56, parent, flags, body=part, missing=True)
                if fd is None:
                    if not create:
                        yield None
                        return
                    self.request(34, parent, 0o700, body=part)
                    self.request(82, parent)
                    fd = self.request(56, parent, flags, body=part)
                stack.callback(self.request, 57, fd)
                info = self.request(80, fd, limit=128)
                mode, _, owner = struct.unpack_from("<III", info, 16)
                if not stat.S_ISDIR(mode) or owner != self.uid or mode & 0o022:
                    raise Unavailable
                parent = fd
            yield parent

    def inspect(self, fd):
        info = self.request(80, fd, limit=128)
        mode, links, owner = struct.unpack_from("<III", info, 16)
        size, = struct.unpack_from("<Q", info, 48)
        if not stat.S_ISREG(mode) or owner != self.uid or links != 1 or not 0 < size <= 4096 or mode & 0o022:
            raise Unavailable
        return info[:32], self.request(67, fd, size, limit=size)

    def read(self, parent, name):
        fd = self.request(56, parent, NOFOLLOW | NONBLOCK, body=name, missing=True)
        if fd is None:
            return None
        try:
            return self.inspect(fd)
        finally:
            self.request(57, fd)

    def create(self, folder, value):
        name = b".datetime-" + os.urandom(12).hex().encode("ascii") + b"\0"
        fd = self.request(56, folder, CREAT | EXCL | NOFOLLOW | 1, 0o600, body=name)
        data = b'{"timeFormat":"' + value + b'"}\n'
        try:
            try:
                if self.request(64, fd, body=data) != len(data):
                    raise Unavailable
                self.request(82, fd)
            finally:
                self.request(57, fd)
            self.request(276, folder, folder, 1, body=name + CLOCK)
        except Unavailable:
            self.request(35, folder, body=name)
            raise
        self.request(82, folder)

    def update(self, value):
        if not self.writable or not self.readable or value not in (b"12", b"24"):
            raise Unavailable
        with self.folder(self.original is None) as folder:
            if folder is None:
                raise Unavailable
            if self.original is None:
                self.create(folder, value)
            else:
                fd = self.request(56, folder, NOFOLLOW | NONBLOCK | 2, body=CLOCK)
                try:
                    if self.inspect(fd) != self.original:
                        raise Unavailable
                    offset = FORMAT.fullmatch(self.original[1]).start(1)
                    if self.request(68, fd, 0, offset, body=value) != len(value):
                        raise Unavailable
                    self.request(82, fd)
                finally:
                    self.request(57, fd)
            current = self.read(folder, CLOCK)
            match = current and FORMAT.fullmatch(current[1])
            if not match or match[1] != value:
                raise Unavailable
            self.original = current
            self.clock = value.decode("ascii")

    def send(self, peer, error=False):
        state = dict(theme=self.theme, timeFormat=self.clock, writable=self.writable, homeMode=self.home_mode, error=error)
        if self.wallpaper:
            state["wallpaper"] = self.wallpaper
            self.wallpaper = None
        peer.sendall(json.dumps(state, separators=(",", ":")).encode("ascii") + b"\n")

    def serve(self, peer):
        self.send(peer)
        pending = b""
        while data := peer.recv(64):
            pending += data
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                if line not in (b"12", b"24") or not self.writable:
                    raise ValueError("Unexpected Pond clock request")
                try:
                    self.update(line)
                except Unavailable:
                    self.send(peer, error=True)
                else:
                    self.send(peer)
            if len(pending) > 2:
                raise ValueError("Oversized Pond clock request")


@contextlib.contextmanager
def preferences(root, *, sidebar, writable):
    if not sidebar or root is None:
        yield None
        return
    uid, _ = filesystem_request(root.shell, 175)
    if not 1000 <= uid <= 60000:
        yield None
        return
    with fork_connection(root.shell) as channel:
        service = Preferences(channel, uid, writable)
        parent, panel = socket.socketpair()
        with parent, panel, concurrent.futures.ThreadPoolExecutor(1) as pool:
            worker = pool.submit(service.serve, parent)
            try:
                yield panel
            finally:
                panel.close()
                with contextlib.suppress(OSError):
                    parent.shutdown(socket.SHUT_RDWR)
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    worker.result(timeout=40)
