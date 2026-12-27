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
THEME = b"theme.json\0"
THEMES = ("daylight", "hazel", "wisteria", "north", "unthemed")
THEME_KEYS = tuple(name.encode("ascii") for name in THEMES)
THEME_REQUESTS = {b"theme " + key: key for key in THEME_KEYS}
NOREPLACE, EXCHANGE = 1, 2
FORMAT = re.compile(rb'\s*\{\s*"timeFormat"\s*:\s*"(12|24)"\s*\}\s*')


class Unavailable(Exception):
    pass


class SettingsFiles:
    def __init__(self, channel, uid):
        self.channel = channel
        self.uid = uid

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
    def folder(self, create, *, parts=(b".config\0", b"pond-interface\0")):
        with contextlib.ExitStack() as stack:
            flags = DIRECTORY | NOFOLLOW | NONBLOCK
            parent = self.request(56, AT_FDCWD, flags, body=b".\0")
            stack.callback(self.request, 57, parent)
            for part in parts:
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

    def inspect(self, fd, *, limit=4096):
        info = self.request(80, fd, limit=128)
        mode, links, owner = struct.unpack_from("<III", info, 16)
        size, = struct.unpack_from("<Q", info, 48)
        if not stat.S_ISREG(mode) or owner != self.uid or links != 1 or not 0 < size <= limit or mode & 0o022:
            raise Unavailable
        return info[:32], self.request(67, fd, size, limit=size)

    def read(self, parent, name, *, limit=4096):
        fd = self.request(56, parent, NOFOLLOW | NONBLOCK, body=name, missing=True)
        if fd is None:
            return None
        try:
            return self.inspect(fd, limit=limit)
        finally:
            self.request(57, fd)


def niri_config(root, uid):
    from pond_niri import MAX_FILE, configure, selected_files

    home = (b".config\0", b"niri\0")
    shared = b"/usr/share/pond-interface/config/niri/shell"
    with fork_connection(root.shell) as channel:
        source = SettingsFiles(channel, uid)
        package = SettingsFiles(channel, 0)
        try:
            with source.folder(False, parts=home) as folder:
                if folder is None:
                    return None
                config = source.read(folder, b"config.kdl\0", limit=MAX_FILE)
                if config is None:
                    return None
                files = {"config.kdl": config[1]}
                active = selected_files(config[1])
                if any(name.startswith("cfg/") for name in active):
                    with contextlib.suppress(Unavailable), source.folder(False, parts=(*home, b"cfg\0")) as cfg:
                        if cfg is not None:
                            for name in ("layout.kdl", "animation.kdl", "input.kdl", "keybinds.kdl"):
                                entry = "cfg/" + name
                                if entry in active:
                                    with contextlib.suppress(Unavailable):
                                        record = source.read(cfg, name.encode("ascii") + b"\0", limit=MAX_FILE)
                                        if record is not None:
                                            files[entry] = record[1]
                active = selected_files(config[1], files)
                if not any(name.startswith("shell/") for name in active):
                    return configure(files)
                link, path = filesystem_request(channel, 78, folder, 256, body=b"shell\0", limit=256)
                if link == len(shared) and path == shared:
                    for name in ("shell/layout.kdl", "shell/animation.kdl"):
                        if name not in active:
                            continue
                        path = shared + b"/" + name.split("/")[1].encode("ascii") + b"\0"
                        with contextlib.suppress(Unavailable):
                            fd = package.request(437, AT_FDCWD, NONBLOCK, 5, body=path)
                            try:
                                files[name] = package.inspect(fd, limit=MAX_FILE)[1]
                            finally:
                                package.request(57, fd)
        except Unavailable:
            return None
    return configure(files)


class Preferences(SettingsFiles):
    def __init__(self, channel, uid, writable):
        super().__init__(channel, uid)
        self.home_mode = None
        self.writable = False
        self.theme = "daylight"
        self.theme_original = None
        self.theme_readable = False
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
                with contextlib.suppress(Unavailable, ValueError, RecursionError):
                    self.load_theme(folder)
                if folder is not None:
                    self.wallpaper = wallpaper(channel, uid, folder)
                    self.original = self.read(folder, CLOCK)
                    if self.original is not None:
                        match = FORMAT.fullmatch(self.original[1])
                        if not match:
                            return
                        self.clock = match[1].decode("ascii")
            self.readable = True
        except Unavailable:
            pass

    def load_theme(self, folder):
        if folder is not None:
            self.theme_original = self.read(folder, THEME)
        if self.theme_original is not None:
            pairs = json.loads(self.theme_original[1].decode("utf-8"), object_pairs_hook=tuple)
            if not isinstance(pairs, tuple):
                return
            names = [value for key, value in pairs if key == "theme"]
            if len(names) != 1 or names[0] not in THEMES:
                return
            self.theme = names[0]
            if len(pairs) != 1:
                return
        self.theme_readable = True

    def create(self, folder, value):
        self.publish(folder, CLOCK, b'{"timeFormat":"' + value + b'"}\n')

    def publish(self, folder, target, data, previous=None):
        name = b"." + target.removesuffix(b".json\0") + b"-" + os.urandom(12).hex().encode("ascii") + b"\0"
        fd = self.request(56, folder, CREAT | EXCL | NOFOLLOW | 2, 0o600, body=name)
        identity = None
        try:
            identity = self.request(80, fd, limit=128)[:16]
            if self.request(64, fd, body=data) != len(data):
                raise Unavailable
            self.request(82, fd)
            staged = self.inspect(fd)
            if staged[1] != data or self.read(folder, name) != staged or self.read(folder, target) != previous:
                raise Unavailable
            flags = NOREPLACE if previous is None else EXCHANGE
            self.request(276, folder, folder, flags, body=name + target)
            if previous is not None:
                try:
                    if self.read(folder, name) != previous:
                        raise Unavailable
                except Unavailable:
                    if self.read(folder, target) == staged:
                        self.request(276, folder, folder, EXCHANGE, body=name + target)
                        self.request(82, folder)
                    raise
            self.request(82, folder)
            if self.read(folder, target) != staged:
                raise Unavailable
            if previous is not None:
                if self.read(folder, name) != previous:
                    raise Unavailable
                self.request(35, folder, body=name)
                self.request(82, folder)
            return staged
        except Unavailable:
            current = self.request(79, folder, 0x100, body=name, limit=128, missing=True)
            if current is not None and current[:16] == identity:
                self.request(35, folder, body=name)
                self.request(82, folder)
            raise
        finally:
            self.request(57, fd)

    def update_theme(self, value):
        if not self.writable or not self.theme_readable or value not in THEME_KEYS:
            raise Unavailable
        with self.folder(self.theme_original is None) as folder, contextlib.ExitStack() as stack:
            if folder is None:
                raise Unavailable
            if self.theme_original is not None:
                fd = self.request(56, folder, NOFOLLOW | NONBLOCK | 2, body=THEME)
                stack.callback(self.request, 57, fd)
                self.request(25, fd, 6, body=struct.pack("<hh4xqqi4x", 1, 0, 0, 0, 0))
                if self.inspect(fd) != self.theme_original:
                    raise Unavailable
            data = b'{"theme": "' + value + b'"}\n'
            current = self.publish(folder, THEME, data, self.theme_original)
        self.theme_original = current
        self.theme = value.decode("ascii")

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
                try:
                    if line in THEME_REQUESTS:
                        self.update_theme(THEME_REQUESTS[line])
                    elif line in (b"12", b"24") and self.writable:
                        self.update(line)
                    else:
                        raise ValueError("Unexpected Pond preference request")
                except Unavailable:
                    self.send(peer, error=True)
                else:
                    self.send(peer)
            if not any(command.startswith(pending) for command in (b"12", b"24", *THEME_REQUESTS)):
                raise ValueError("Invalid pending Pond preference request")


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
