import contextlib
import ctypes
import fcntl
import json
import os
import socket
import stat
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import home_files as files


class Protocol(unittest.TestCase):
    def test_names(self):
        self.assertEqual(files.name_bytes("Draft – β.txt"), "Draft – β.txt\0".encode())
        for bad in ("", ".", "..", ".hidden", "/", "../first", "a:b", "a\\b", " display", "display ",
                    "trick\u202efile", "zero\0x", "a\n", "x" * 256, "é" * 128, "\ud800", None, 1):
            with self.subTest(name=repr(bad)), self.assertRaises(files.FileError):
                files.name_bytes(bad)

    def test_text(self):
        self.assertEqual(len(files.text_bytes("é" * 32768)), 65536)
        self.assertEqual(files.text_bytes(""), b"")
        for bad in (None, False, "x\0", "\x07", "bad\ud800", "é" * 32769, "bad\033escape"):
            with self.assertRaises(files.FileError):
                files.text_bytes(bad)

    def test_request(self):
        self.assertEqual(files.request(b'{"op":"open","id":3}\n'), dict(op="open", id=3))
        for bad in (b'{"op":"open","id":true}', b'{"op":"list","path":"/"}', b'{"op":"open","id":0}',
                    b'{"op":"open","id":4.0}', b'{"op":"save","text":"a","text":"b"}', b'{"op":"delete"}',
                    b'{"op":"save","name":"name","text":"data"}', b'{"op":"create","name":"path"}', b'[]'):
            with self.assertRaises(files.FileError):
                files.request(bad)

    def test_no_account(self):
        with files.home_files(None, sidebar=True, writable=True) as peer:
            self.assertIsNone(peer)
        with files.home_files(object(), sidebar=False, writable=True) as peer:
            self.assertIsNone(peer)


class Mounted:
    def __init__(self, directory):
        self.base = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        self.opened = set()
        self.lib = ctypes.CDLL(None, use_errno=True)
        self.read_only = False
        self.other = set()
        self.foreign = set()
        self.before_exchange = None
        self.no_attrs = False

    def close(self):
        os.close(self.base)
        if self.opened:
            for fd in self.opened:
                os.close(fd)
            raise AssertionError("Leaked file descriptor")

    @staticmethod
    def syscall(result):
        if result < 0:
            raise OSError(ctypes.get_errno(), "Linux syscall failed")
        return result

    def info(self, value):
        info = bytearray(128)
        device = value.st_dev + (value.st_ino in self.other)
        owner = 1100 + (value.st_ino in self.foreign)
        struct.pack_into("<QQIIII", info, 0, device, value.st_ino, value.st_mode, value.st_nlink, owner, 1101)
        struct.pack_into("<Q", info, 48, value.st_size)
        struct.pack_into("<Q", info, 88, value.st_mtime_ns)
        struct.pack_into("<Q", info, 104, value.st_ctime_ns)
        return bytes(info)

    def request(self, channel, nr, fd=0, arg=0, extra=0, *, limit=0, body=b""):
        try:
            return self.perform(nr, fd, arg, extra, limit, body)
        except OSError as error:
            return -error.errno, b""

    def perform(self, nr, fd, arg, extra, limit, body):
        if 174 <= nr <= 177:
            return 1100 + (nr >= 176), b""
        if nr == 0x10001:
            return 0, b"linxnu\0"
        if nr == 17:
            path = b"/home/linxnu\0"
            return len(path), path
        if nr == 56 and fd == -100:
            if body != b".\0":
                raise AssertionError("The home must be the starting directory")
            fd = self.base
        elif fd not in self.opened:
            raise AssertionError("Unknown descriptor")
        if nr in (34, 35, 56, 79, 276):
            if b"/" in body or not body.endswith(b"\0") or b".." in body.split(b"\0"):
                raise AssertionError("Invalid relative component")
            name = body[:-1]
        if nr == 56:
            if not arg & files.NOFOLLOW:
                raise AssertionError("Missing no-follow")
            flags = os.O_NOFOLLOW | os.O_NONBLOCK | (arg & 3)
            for linux, local in ((files.DIRECTORY, os.O_DIRECTORY), (files.CREAT, os.O_CREAT), (files.EXCL, os.O_EXCL)):
                if arg & linux:
                    flags |= local
            handle = os.open(name, flags, extra, dir_fd=fd)
            self.opened.add(handle)
            return handle, b""
        if nr == 57:
            self.opened.remove(fd)
            os.close(fd)
        elif nr == 44:
            data = bytearray(120)
            struct.pack_into("<Q", data, 0, 0xEF53)
            struct.pack_into("<Q", data, 80, int(self.read_only))
            return 0, bytes(data)
        elif nr == 61:
            buf = ctypes.create_string_buffer(160)
            count = self.syscall(self.lib.getdents64(fd, buf, len(buf)))
            return count, buf.raw[:count]
        elif nr == 79:
            if arg != 0x100:
                raise AssertionError("Missing lstat")
            return 0, self.info(os.stat(name, dir_fd=fd, follow_symlinks=False))
        elif nr == 80:
            return 0, self.info(os.fstat(fd))
        elif nr == 67:
            if not 0 < arg == limit <= 32768:
                raise AssertionError("Unbounded read")
            data = os.pread(fd, arg, extra)
            return len(data), data
        elif nr == 68:
            if not 0 < len(body) <= 32768:
                raise AssertionError("Unbounded write")
            return os.pwrite(fd, body, extra), b""
        elif nr == 291:
            buf = ctypes.create_string_buffer(256)
            self.syscall(self.lib.statx(fd, body, arg, extra, buf))
            return 0, buf.raw
        elif nr == 13:
            return (-38 if self.no_attrs else self.syscall(self.lib.flistxattr(fd, None, 0))), b""
        elif nr == 25:
            if arg != 6:
                raise AssertionError("Unexpected lock")
            fcntl.fcntl(fd, 37, body)
        elif nr == 82:
            os.fsync(fd)
        elif nr == 34:
            os.mkdir(name, arg, dir_fd=fd)
        elif nr == 52:
            os.fchmod(fd, arg)
        elif nr == 35:
            if not name.startswith(b".linxnu-"):
                raise AssertionError("Disallowed removal")
            os.unlink(name, dir_fd=fd)
        elif nr == 276:
            source, dest = name.split(b"\0")
            if arg != fd or extra not in (1, 2):
                raise AssertionError("Unexpected rename")
            if extra == 2 and self.before_exchange:
                callback, self.before_exchange = self.before_exchange, None
                callback()
            self.syscall(self.lib.renameat2(fd, source, arg, dest, extra))
        else:
            raise AssertionError("Unexpected operation")
        return 0, b""


@unittest.skipUnless(sys.platform == "linux" and all(hasattr(ctypes.CDLL(None), name)
                     for name in ("statx", "getdents64", "renameat2")), "Linux filesystem calls required")
class Browser(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.mount = Mounted(self.folder)
        self.stack.callback(self.mount.close)
        self.stack.enter_context(patch.object(files, "filesystem_request", self.mount.request))
        self.service = files.Home(None, 1100, True)
        client, server = socket.socketpair()
        self.stack.enter_context(server)
        self.worker = threading.Thread(target=self.service.serve, args=(server,))
        self.worker.start()
        self.stack.callback(self.worker.join, 3)
        self.client = self.stack.enter_context(client)
        self.client.settimeout(5)
        self.reader = self.stack.enter_context(client.makefile("rb"))

    def send(self, op, **values):
        raw = json.dumps(dict(op=op, **values)).encode() + b"\n"
        self.client.sendall(raw[:3])
        self.client.sendall(raw[3:])
        result = self.reader.readline(files.MAX_REQUEST + 1)
        self.assertTrue(result.endswith(b"\n"))
        return json.loads(result)

    def item(self, name):
        return next(row["id"] for row in self.send("list")["items"] if row["name"] == name)

    def write(self, name, data=b"notes"):
        path = self.folder / name
        path.write_bytes(data)
        path.chmod(0o644)
        return path

    def test_many_entries(self):
        for index in range(files.PAGE * 2 + 5):
            self.write(f"item-{index:03d}")
        first = self.send("list")
        self.assertFalse(first["prev"])
        self.assertTrue(first["next"])
        second = self.send("next")
        self.assertTrue(second["prev"] and second["next"])
        self.assertIn("error", self.send("open", id=first["items"][0]["id"]))
        third = self.send("next")
        self.assertTrue(third["prev"])
        self.assertFalse(third["next"])
        self.assertEqual(len(third["items"]), 5)
        items = [row["name"] for page in (first, second, third) for row in page["items"]]
        self.assertEqual(items, sorted(p.name for p in self.folder.iterdir()))
        self.assertIn("error", self.send("next"))
        self.assertEqual(self.send("prev")["items"][0]["name"], second["items"][0]["name"])
        self.write("new.txt")
        self.assertIn("error", self.send("prev"))

    def test_input_bound(self):
        self.client.sendall(b'{"op":"list","op":"create"}\n')
        self.assertEqual(json.loads(self.reader.readline()), {"error": files.INVALID})
        self.client.sendall(b"x" * (files.MAX_REQUEST + 1))
        self.assertEqual(json.loads(self.reader.readline()), {"error": files.INVALID})
        self.assertEqual(self.reader.read(1), b"")
        self.assertEqual(os.listdir(self.folder), [])

    def test_rejections(self):
        path = self.write("visible.txt")
        self.write(".secret")
        (self.folder / "link").symlink_to(path)
        os.mkfifo(self.folder / "pipe")
        self.mount.other.add(self.write("other.txt").stat().st_ino)
        self.mount.foreign.add(self.write("owner.txt").stat().st_ino)
        (self.folder / "shared").mkdir()
        (self.folder / "shared").chmod(0o777)
        self.assertEqual([row["name"] for row in self.send("list")["items"]], ["visible.txt"])
        self.assertIn("error", self.send("mkdir", name="../tmp"))
        self.assertIn("error", self.send("create", name="link", text="change"))
        self.assertEqual(path.read_bytes(), b"notes")
        for bad in (b"abc\0", b"\xff", b"B" * 65537):
            path.write_bytes(bad)
            self.assertIn("error", self.send("open", id=self.item("visible.txt")))

    def test_folder_navigation(self):
        self.assertEqual(self.send("list")["dir"], "~")
        reply = self.send("mkdir", name="Docs")
        self.assertEqual(reply["items"][0]["name"], "Docs")
        item = reply["items"][0]["id"]
        self.assertEqual(self.send("open", id=item)["dir"], "~/Docs")
        self.assertIn("error", self.send("open", id=item))
        reply = self.send("create", name="café", text="")
        self.assertEqual(reply, dict(dir="~/Docs", name="café", text="", writable=True))
        self.assertEqual(self.send("up")["dir"], "~/Docs")
        target = self.folder / "Docs" / "café"
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(self.send("up")["dir"], "~")
        self.assertIn("error", self.send("mkdir", name="Docs"))
        self.assertIn("items", self.send("rename", id=self.item("Docs"), name="Letters"))
        self.assertTrue((self.folder / "Letters" / "café").exists())

    def test_atomic_edit(self):
        document = self.write("first")
        other = self.write("other")
        old = document.stat().st_ino
        self.assertIn("error", self.send("rename", id=self.item("first"), name="other"))
        self.assertIn("items", self.send("rename", id=self.item("first"), name="draft"))
        current = self.folder / "draft"
        self.assertEqual(current.stat().st_ino, old)
        self.assertIn("error", self.send("create", name="draft", text="new"))
        self.assertEqual(self.send("open", id=self.item("draft"))["text"], "notes")
        large = "ア" * 21845 + "\n"
        self.assertEqual(self.send("save", text=large)["text"], large)
        self.assertEqual(current.read_bytes(), large.encode())
        self.assertEqual(stat.S_IMODE(current.stat().st_mode), 0o644)
        self.assertEqual(self.send("save", text="")["text"], "")
        self.assertEqual(current.read_bytes(), b"")
        self.assertEqual(other.read_bytes(), b"notes")
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["draft", "other"])

    def test_directory_moved(self):
        self.assertIn("items", self.send("mkdir", name="Docs"))
        self.assertIn("items", self.send("open", id=self.item("Docs")))
        self.assertTrue(self.send("create", name="info", text="hello")["writable"])
        current = self.folder / "Docs"
        moved = self.folder / "Moved"
        current.rename(moved)
        current.symlink_to(moved, target_is_directory=True)
        self.assertIn("error", self.send("save", text="other"))
        self.assertEqual((moved / "info").read_bytes(), b"hello")
        current.unlink()
        current.mkdir()
        self.assertIn("error", self.send("save", text="changed"))
        self.assertEqual(list(current.iterdir()), [])

    def test_read_only(self):
        path = self.write("test")
        self.mount.read_only = True
        reply = self.send("list")
        self.assertFalse(reply["writable"])
        entry = reply["items"][0]["id"]
        for op, fields in (("create", dict(name="new", text="secret")), ("mkdir", dict(name="folder")),
                           ("rename", dict(id=entry, name="changed"))):
            self.assertIn("error", self.send(op, **fields))
        self.assertFalse(self.send("open", id=entry)["writable"])
        self.assertIn("error", self.send("save", text="changed"))
        self.assertEqual(path.read_bytes(), b"notes")
        self.assertEqual(list(self.folder.iterdir()), [path])
        self.mount.read_only = False
        self.service.allowed = False
        self.assertFalse(self.send("list")["writable"])

    def test_special_metadata(self):
        path = self.write("test")
        for mode in (0o400, 0o755, 0o664):
            path.chmod(mode)
            self.assertFalse(self.send("open", id=self.item("test"))["writable"])
            self.assertIn("error", self.send("save", text="new"))
        path.chmod(0o644)
        self.mount.no_attrs = True
        self.assertFalse(self.send("open", id=self.item("test"))["writable"])
        self.mount.no_attrs = False
        linked = self.folder / "alias"
        linked.hardlink_to(path)
        self.assertFalse(self.send("open", id=self.item("test"))["writable"])
        linked.unlink()
        os.setxattr(path, "user.private", b"original")
        self.assertFalse(self.send("open", id=self.item("test"))["writable"])
        self.assertIn("error", self.send("save", text="changed"))
        self.assertEqual(os.getxattr(path, "user.private"), b"original")
        self.assertEqual(path.read_bytes(), b"notes")

    def test_conflict(self):
        path = self.write("notes")
        self.assertTrue(self.send("open", id=self.item("notes"))["writable"])
        with path.open("r+b") as other:
            fcntl.fcntl(other, 37, files.LOCK)
            self.assertIn("error", self.send("save", text="ours"))
        path.write_bytes(b"another edit")
        self.assertIn("error", self.send("save", text="ours"))
        self.assertEqual(path.read_bytes(), b"another edit")
        self.assertTrue(self.send("open", id=self.item("notes"))["writable"])
        self.mount.before_exchange = lambda: path.write_bytes(b"late change")
        self.assertIn("error", self.send("save", text="ours"))
        self.assertEqual(path.read_bytes(), b"late change")
        self.assertEqual(list(self.folder.iterdir()), [path])
        self.assertTrue(self.send("open", id=self.item("notes"))["writable"])
        fresh = self.write("replacement", b"new identity")
        self.mount.before_exchange = lambda: fresh.replace(path)
        self.assertIn("error", self.send("save", text="ours"))
        self.assertEqual(path.read_bytes(), b"new identity")
        self.assertEqual(list(self.folder.iterdir()), [path])


if __name__ == "__main__":
    unittest.main()
