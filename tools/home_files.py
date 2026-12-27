import concurrent.futures
import contextlib
import json
import os
import re
import socket
import stat
import struct
from typing import NamedTuple

from applications import fork_connection
from pond_settings import AT_FDCWD, CREAT, DIRECTORY, EXCHANGE, EXCL, NOFOLLOW, NONBLOCK, NOREPLACE
from session import filesystem_request

PAGE = 24
MAX_TEXT = 65536
MAX_REQUEST = 196608
MAX_ENTRIES = 4096
MAX_DEPTH = 32
READ = NOFOLLOW | NONBLOCK
LOCK = struct.pack("<hh4xqqi4x", 1, 0, 0, 0, 0)
CHANGED = "The file or folder changed. Reopen it before trying again."
READ_ONLY = "This file or folder is read-only."
INVALID = "Invalid file request."
UNAVAILABLE = "Linux could not complete the file operation."
RECOVERY = "The save could not be verified. Check the folder in Linux before editing again."
OPS = {"list": (), "up": (), "next": (), "prev": (), "open": ("id",), "rename": ("id", "name"),
       "mkdir": ("name",), "create": ("name", "text"), "save": ("text",)}


class FileError(Exception):
    pass


def require(valid, message=UNAVAILABLE):
    if not valid:
        raise FileError(message)


def name_bytes(name):
    require(isinstance(name, str) and name.isprintable() and name and name == name.strip() and
            not name.startswith(".") and "/" not in name and "\\" not in name and ":" not in name,
            "Choose a visible name without path separators or surrounding spaces.")
    raw = name.encode("utf-8")
    require(len(raw) <= 255, "This name exceeds 255 UTF-8 bytes.")
    return raw + b"\0"


def text_bytes(text):
    require(isinstance(text, str) and all(c in "\t\n\r" or c.isprintable() for c in text),
            "Only plain UTF-8 text is supported.")
    raw = text.encode("utf-8")
    require(len(raw) <= MAX_TEXT, "Only text files up to 64 KiB are supported.")
    return raw


def unique(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), INVALID)
    return data


def request(line):
    data = json.loads(line.decode("utf-8"), object_pairs_hook=unique)
    require(type(data) is dict and isinstance(data.get("op"), str) and data["op"] in OPS, INVALID)
    require(data.keys() == {"op", *OPS[data["op"]]}, INVALID)
    if "id" in data:
        require(type(data["id"]) is int and 0 < data["id"] < 1 << 31, INVALID)
    if "name" in data:
        name_bytes(data["name"])
    if "text" in data:
        text_bytes(data["text"])
    return data


class Info(NamedTuple):
    device: int
    inode: int
    mode: int
    links: int
    uid: int
    gid: int
    size: int
    modified: bytes
    changed: bytes

    @property
    def directory(self):
        return stat.S_ISDIR(self.mode)

    @classmethod
    def parse(cls, data):
        require(len(data) == 128)
        fields = struct.unpack_from("<QQIIII", data)
        size, = struct.unpack_from("<Q", data, 48)
        return cls(*fields, size, data[88:104], data[104:120])


class Document(NamedTuple):
    name: str
    info: Info
    data: bytes
    writable: bool


class Home:
    def __init__(self, channel, uid, writable):
        self.channel = channel
        self.uid = uid
        self.allowed = writable is True
        self.path = []
        self.page = self.sequence = 0
        self.items = {}
        self.document = None
        self.listed = None
        ids = [self.call(n) for n in range(174, 178)]
        self.gid = ids[2]
        require(1000 <= uid <= 60000 and 1 <= self.gid <= 60000 and ids == [uid, uid, self.gid, self.gid])
        name = self.call(0x10001, uid, limit=33)
        require(re.fullmatch(rb"[a-z_][a-z_0-9-]{0,31}\0", name))
        self.home = b"/home/" + name
        self.check_home()
        with self.open(AT_FDCWD, b".\0", READ | DIRECTORY) as fd:
            self.base = self.info(fd)
            require(self.base.directory and self.trusted(self.base))
            self.mount_writable(fd)

    def call(self, number, *args, body=b"", limit=0):
        status, data = filesystem_request(self.channel, number, *args, body=body, limit=limit)
        if status < 0:
            reason = {-2: CHANGED, -11: "Another app is using this file.", -13: READ_ONLY,
                      -17: "That name is already in use.", -28: "Linux storage is full.", -30: READ_ONLY,
                      -40: CHANGED, -122: "The Linux storage quota was reached."}
            raise FileError(reason.get(status, UNAVAILABLE))
        if limit:
            require(status == (len(data) if number in (17, 61, 67) else 0))
            return data
        return status

    def check_home(self):
        require(self.call(17, 0, 128, limit=128) == self.home, CHANGED)

    def mount_writable(self, fd):
        buf = self.call(44, fd, limit=120)
        require(len(buf) == 120 and struct.unpack_from("<Q", buf)[0] in (0xEF53, 0x9123683E))
        flags, = struct.unpack_from("<Q", buf, 80)
        return self.allowed and not flags & 1

    @contextlib.contextmanager
    def open(self, folder, name, flags, mode=0):
        fd = self.call(56, folder, flags, mode, body=name)
        try:
            yield fd
        finally:
            self.call(57, fd)

    def info(self, fd):
        return Info.parse(self.call(80, fd, limit=128))

    def lookup(self, folder, name):
        return Info.parse(self.call(79, folder, 0x100, body=name, limit=128))

    def trusted(self, info):
        return (info.device == self.base.device and info.uid == self.uid and
                ((info.directory and not info.mode & 0o022) or stat.S_ISREG(info.mode)))

    @property
    def location(self):
        return "/".join(["~", *(name for name, _ in self.path)])

    @contextlib.contextmanager
    def folder(self, path):
        self.check_home()
        with contextlib.ExitStack() as stack:
            parent = AT_FDCWD
            for name, expected in [(b".\0", self.base), *((name_bytes(n), info) for n, info in path)]:
                parent = stack.enter_context(self.open(parent, name, READ | DIRECTORY))
                current = self.info(parent)
                require(current.directory and self.trusted(current) and current[:3] == expected[:3], CHANGED)
            writable = self.mount_writable(parent) and current.mode & 0o300 == 0o300
            yield parent, current, writable

    def confirm(self):
        with self.folder(self.path) as (_, _, writable):
            require(writable, READ_ONLY)

    def entries(self, fd):
        seen = 0
        found = {}
        while block := self.call(61, fd, 32768, limit=32768):
            start = 0
            while start < len(block):
                seen += 1
                require(seen <= MAX_ENTRIES + 2, "This folder has more than 4,096 entries.")
                require(len(block) - start >= 20)
                inode, _, size, kind = struct.unpack_from("<QQHB", block, start)
                require(size >= 20 and size % 8 == 0 and start + size <= len(block))
                raw, nul, _ = block[start + 19:start + size].partition(b"\0")
                start += size
                require(nul and raw)
                if kind not in (0, 4, 8) or raw.startswith(b"."):
                    continue
                try:
                    name = raw.decode("utf-8")
                    label = name_bytes(name)
                except (UnicodeError, FileError):
                    continue
                info = self.lookup(fd, label)
                if not self.trusted(info):
                    continue
                require(info.inode == inode and name not in found, CHANGED)
                found[name] = info
        return sorted(found.items(), key=lambda item: (not item[1].directory, item[0].casefold(), item[0]))

    def listing(self, path, page=0, previous=None):
        with self.folder(path) as (fd, current, writable):
            require(previous is None or current == previous, CHANGED)
            entries = self.entries(fd)
            require(self.info(fd) == current, CHANGED)
        start = page * PAGE
        require(page == 0 or 0 < start < len(entries), "No more entries in that direction.")
        items, shown = {}, []
        for name, info in entries[start:start + PAGE]:
            self.sequence += 1
            require(self.sequence < 1 << 31)
            items[self.sequence] = name, info
            shown.append(dict(id=self.sequence, name=name, dir=info.directory, size=0 if info.directory else info.size))
        self.items, self.page, self.path = items, page, path
        self.listed, self.document = current, None
        return dict(writable=writable, dir=self.location, items=shown, prev=page > 0, next=start + PAGE < len(entries))

    def data(self, fd, info):
        require(self.trusted(info) and stat.S_ISREG(info.mode), CHANGED)
        require(info.size <= MAX_TEXT, "Only text files up to 64 KiB are supported.")
        content = bytearray()
        while len(content) < info.size:
            size = min(32768, info.size - len(content))
            chunk = self.call(67, fd, size, len(content), limit=size)
            require(chunk, CHANGED)
            content.extend(chunk)
        require(self.info(fd) == info, CHANGED)
        return bytes(content)

    def editable(self, fd, info):
        if (not self.trusted(info) or info.links != 1 or info.gid != self.gid or
                not stat.S_ISREG(info.mode) or stat.S_IMODE(info.mode) not in (0o600, 0o640, 0o644)):
            return False
        try:
            result = self.call(291, fd, 0x1100, 0x7ff, body=b"\0", limit=256)
            return len(result) == 256 and not any(result[8:16]) and self.call(13, fd) == 0
        except FileError:
            return False

    def display(self, document):
        self.items = {}
        self.listed = None
        self.document = document
        return dict(writable=document.writable, dir=self.location, name=document.name,
                    text=document.data.decode("utf-8"))

    def read(self, parent, name, expected, writable):
        label = name_bytes(name)
        with self.open(parent, label, READ) as fd:
            require(self.info(fd) == expected, CHANGED)
            data = self.data(fd, expected)
            try:
                text_bytes(data.decode("utf-8"))
            except UnicodeError as error:
                raise FileError("Only plain UTF-8 text is supported.") from error
            edit = writable and b"\r" not in data and self.editable(fd, expected)
            require(self.lookup(parent, label) == expected, CHANGED)
            return Document(name, expected, data, edit)

    def check_file(self, parent, name, fd, info, data, *, moved=False):
        actual = self.info(fd)
        require(actual[:-1] == info[:-1] if moved else actual == info, CHANGED)
        require(self.editable(fd, actual) and self.data(fd, actual) == data and
                self.lookup(parent, name) == actual, CHANGED)
        return actual

    def lock(self, fd):
        require(self.call(25, fd, 6, body=LOCK) == 0)

    def move(self, parent, source, destination, flags=NOREPLACE):
        require(self.call(276, parent, parent, flags, body=source + destination) == 0)

    def publish(self, parent, name, data, original=None, prior=None):
        label = name_bytes(name)
        if not original:
            status, _ = filesystem_request(self.channel, 79, parent, 0x100, body=label, limit=128)
            require(status == -2, "Choose an unused file name.")
        mode = stat.S_IMODE(original.info.mode) if original else 0o600
        temp = b".linxnu-" + os.urandom(16).hex().encode("ascii") + b"\0"
        with self.open(parent, temp, READ | CREAT | EXCL | 2, 0o600) as fd:
            created = self.info(fd)
            cleanup = True
            try:
                require(self.editable(fd, created) and created.size == 0, READ_ONLY)
                self.lock(fd)
                for offset in range(0, len(data), 32768):
                    chunk = data[offset:offset + 32768]
                    require(self.call(68, fd, 0, offset, body=chunk) == len(chunk))
                if mode != stat.S_IMODE(created.mode):
                    self.call(52, fd, mode)
                self.call(82, fd)
                staged = self.info(fd)
                require(staged[:2] == created[:2] and stat.S_IMODE(staged.mode) == mode, READ_ONLY)
                self.check_file(parent, temp, fd, staged, data)
                self.confirm()
                if original:
                    self.check_file(parent, label, prior, original.info, original.data)
                self.move(parent, temp, label, EXCHANGE if original else NOREPLACE)
                cleanup = False
                try:
                    saved = self.check_file(parent, label, fd, staged, data, moved=True)
                    if original:
                        displaced = self.check_file(parent, temp, prior, original.info, original.data, moved=True)
                    self.call(82, parent)
                    self.confirm()
                    self.check_file(parent, label, fd, saved, data)
                    if original:
                        self.check_file(parent, temp, prior, displaced, original.data)
                except FileError as error:
                    if original:
                        try:
                            displaced = self.lookup(parent, temp)
                            self.check_file(parent, label, fd, staged, data, moved=True)
                            require(self.trusted(displaced) and not displaced.directory, RECOVERY)
                            self.move(parent, temp, label, EXCHANGE)
                            self.call(82, parent)
                            require(self.lookup(parent, label)[:-1] == displaced[:-1], RECOVERY)
                            self.check_file(parent, temp, fd, staged, data, moved=True)
                            cleanup = True
                        except FileError as failure:
                            raise FileError(RECOVERY) from failure
                        raise FileError(CHANGED) from error
                    raise FileError(RECOVERY) from error
                if original:
                    self.call(35, parent, body=temp)
                    self.call(82, parent)
                return Document(name, saved, data, True)
            finally:
                if cleanup:
                    current = self.lookup(parent, temp)
                    require(current[:2] == created[:2] and current.links == 1, RECOVERY)
                    self.call(35, parent, body=temp)
                    self.call(82, parent)

    def save(self, parent, data):
        original = self.document
        require(original and original.writable, READ_ONLY)
        label = name_bytes(original.name)
        require(self.lookup(parent, label) == original.info, CHANGED)
        with self.open(parent, label, READ | 2) as fd:
            self.lock(fd)
            self.check_file(parent, label, fd, original.info, original.data)
            if data == original.data:
                return original
            return self.publish(parent, original.name, data, original, fd)

    def rename(self, parent, name, info, new):
        source, target = name_bytes(name), name_bytes(new)
        require(info.directory or info.links == 1, READ_ONLY)
        require(source != target, "Choose a different name.")
        self.confirm()
        require(self.lookup(parent, source) == info, CHANGED)
        self.move(parent, source, target)
        renamed = self.lookup(parent, target)
        if renamed[:-1] != info[:-1]:
            require(self.lookup(parent, target) == renamed, RECOVERY)
            self.move(parent, target, source)
            self.call(82, parent)
            raise FileError(CHANGED)
        self.call(82, parent)
        require(self.lookup(parent, target) == renamed, CHANGED)

    def mkdir(self, parent, name):
        target = name_bytes(name)
        self.confirm()
        self.call(34, parent, 0o700, body=target)
        with self.open(parent, target, READ | DIRECTORY) as fd:
            info = self.info(fd)
            require(info.directory and self.trusted(info) and stat.S_IMODE(info.mode) == 0o700)
            self.call(82, fd)
            self.call(82, parent)
            require(self.lookup(parent, target) == info, CHANGED)

    def respond(self, data):
        op = data["op"]
        if op == "list":
            return self.listing(self.path)
        if op == "up":
            return self.listing(self.path if self.document else self.path[:-1])
        if op in ("prev", "next"):
            require(self.listed is not None, INVALID)
            return self.listing(self.path, self.page + (1 if op == "next" else -1), self.listed)
        with self.folder(self.path) as (parent, current, writable):
            if op == "save":
                require(writable, READ_ONLY)
                require("\r" not in data["text"], "Use Linux line endings for edits.")
                return self.display(self.save(parent, text_bytes(data["text"])))
            require(self.listed == current or (self.listed is None and op in ("create", "mkdir")), CHANGED)
            if op in ("open", "rename"):
                require(data["id"] in self.items, CHANGED)
                name, info = self.items[data["id"]]
                require(self.lookup(parent, name_bytes(name)) == info, CHANGED)
                if op == "open":
                    if info.directory:
                        path = [*self.path, (name, info)]
                        require(len(path) <= MAX_DEPTH and len(self.home) + sum(len(name_bytes(n)) for n, _ in path)
                                <= 4096, "This folder is too deep.")
                        return self.listing(path)
                    return self.display(self.read(parent, name, info, writable))
                require(writable, READ_ONLY)
                self.rename(parent, name, info, data["name"])
            elif op == "mkdir":
                require(writable, READ_ONLY)
                self.mkdir(parent, data["name"])
            elif op == "create":
                require(writable, READ_ONLY)
                require("\r" not in data["text"], "Use Linux line endings for edits.")
                return self.display(self.publish(parent, data["name"], text_bytes(data["text"])))
            else:
                raise FileError(INVALID)
        return self.listing(self.path)

    def serve(self, peer):
        with peer.makefile("rb") as stream:
            while line := stream.readline(MAX_REQUEST + 1):
                try:
                    require(line.endswith(b"\n") and len(line) <= MAX_REQUEST, INVALID)
                    try:
                        data = request(line)
                    except (ValueError, RecursionError) as error:
                        raise FileError(INVALID) from error
                    answer = self.respond(data)
                except FileError as error:
                    answer = {"error": str(error)}
                peer.sendall(json.dumps(answer, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
                if not line.endswith(b"\n") or len(line) > MAX_REQUEST:
                    peer.shutdown(socket.SHUT_WR)
                    return


@contextlib.contextmanager
def home_files(root, *, sidebar, writable):
    if not sidebar or root is None:
        yield None
        return
    uid, _ = filesystem_request(root.shell, 175)
    if not 1000 <= uid <= 60000:
        yield None
        return
    with fork_connection(root.shell) as channel:
        try:
            service = Home(channel, uid, writable)
        except FileError:
            yield None
            return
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
