import ctypes
import mmap
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


Read = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong)


class Source(ctypes.Structure):
    _fields_ = [("read", Read), ("context", ctypes.c_void_p), ("length", ctypes.c_ulong)]


def changed(block, pos, value, size=8):
    data = bytearray(block)
    data[pos:pos+size] = value.to_bytes(size, "little")
    crc = 0xffffffff
    for octet in data[32:]:
        crc ^= octet
        for _ in range(8):
            crc = (crc >> 1) ^ (0x82f63b78 if crc & 1 else 0)
    struct.pack_into("<I", data, 0, crc ^ 0xffffffff)
    return bytes(data)


class BtrfsTests(unittest.TestCase):
    size = 128 << 20

    @classmethod
    def setUpClass(cls):
        image = Path("build/sample.btrfs")
        info = image.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != cls.size:
            raise ValueError("Expected the generated Btrfs image")
        with image.open("rb") as sample:
            sample.seek(64 << 10)
            cls.first = sample.read(4096)
            sample.seek(64 << 20)
            cls.second = sample.read(4096)
        if len(cls.first) != 4096 or len(cls.second) != 4096:
            raise ValueError("Short superblock")
        workspace = tempfile.TemporaryDirectory()
        cls.addClassCleanup(workspace.cleanup)
        lib = Path(workspace.name) / "check.so"
        shared = "-dynamiclib" if sys.platform == "darwin" else "-shared"
        subprocess.run([os.environ.get("HOSTCC", "cc"), shared, "-fPIC", "-std=c11", "-Wall",
                        "-Wextra", "-Werror", "lab/btrfs.c", "-o", lib], check=True)
        cls.check = ctypes.CDLL(str(lib)).btrfs_sample
        cls.check.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong]
        cls.check.restype = ctypes.c_int
        root = Path(workspace.name) / "root.so"
        subprocess.run([os.environ.get("HOSTCC", "cc"), shared, "-fPIC", "-std=c11", "-Wall",
                        "-Wextra", "-Werror", "-DLINXNU_ROOT", "lab/btrfs.c", "-o", root], check=True)
        cls.mountable = ctypes.CDLL(str(root)).btrfs_root
        cls.mountable.argtypes = [ctypes.c_char_p, ctypes.POINTER(Source)]
        cls.mountable.restype = ctypes.c_int

    def test_first_boot_ids(self):
        original = int.from_bytes(self.first[32:48], "little")
        installed = original ^ (1 << 61)
        features = int.from_bytes(self.first[188:196], "little")

        def updated(block):
            return changed(changed(changed(block, 571, original, 16), 32, installed, 16), 188, features | 1024)

        def accepted(primary, mirror):
            @Read
            def read(context, offset, target, size):
                if offset != 64 << 20 or size != 4096:
                    return -1
                ctypes.memmove(target, mirror, size)
                return 0

            return self.mountable(primary, Source(read, None, self.size))

        first, second = map(updated, (self.first, self.second))
        self.assertEqual(accepted(self.first, self.second), 1)
        self.assertEqual(accepted(first, second), 1)
        self.assertEqual(self.check(first, second, self.size), 0)
        self.assertEqual(accepted(first, self.second), 0)
        for pos, value, width in (
            (32, 0, 16), (32, original, 16), (283, installed, 16), (571, 0, 16), (571, original ^ 1, 16),
            (188, features, 8), (188, features | 1024 | (1 << 63), 8),
            (56, 1 | (1 << 35), 8), (56, 1 | (1 << 36), 8)
        ):
            with self.subTest(position=pos, value=value):
                self.assertEqual(accepted(changed(first, pos, value, width), changed(second, pos, value, width)), 0)

    def test_valid(self):
        self.assertEqual(self.check(self.first, self.second, self.size), 1)
        self.assertEqual(changed(self.first, 48, 65536), self.first)
        self.assertEqual(changed(self.second, 48, 67108864), self.second)

    def test_bounds(self):
        for size in (0, self.size - 1, self.size + 1, 2**64 - 1):
            self.assertEqual(self.check(self.first, self.second, size), 0)
        for first, second in ((None, self.second), (self.first, None), (self.first, self.first),
                              (self.second, self.first), (self.second, self.second)):
            self.assertEqual(self.check(first, second, self.size), 0)

    def test_checksums_and_disagreement(self):
        for i in (0, 4, 31, 32, 48, 72, 1024, 4095):
            block = bytearray(self.first)
            block[i] ^= 1
            self.assertEqual(self.check(bytes(block), self.second, self.size), 0)
        other = changed(self.second, 72, 999)
        self.assertEqual(self.check(self.first, other, self.size), 0)

    def test_unsupported_even_with_valid_checksums(self):
        for pos, value, size in (
            (56, 5, 8), (56, 1 << 32 | 1, 8), (64, 0, 8), (72, 0, 8),
            (80, 1, 8), (88, self.size, 8), (96, 4096, 8), (104, 1, 8),
            (112, self.size - 4096, 8), (120, self.size + 1, 8), (136, 2, 8),
            (144, 16384, 4), (148, 0, 4), (156, 512, 4), (172, 1, 8), (180, 1, 8),
            (180, 0xb, 8), (180, 0x1b, 8),
            (188, 0x371 | 1 << 7, 8), (196, 1, 2), (200, 1, 1), (201, 2, 8),
            (209, self.size * 2, 8), (217, self.size + 1, 8), (233, 512, 4),
            (237, 1, 8), (267, 0, 16), (283, 0, 16)
        ):
            with self.subTest(offset=pos):
                first = changed(self.first, pos, value, size)
                second = changed(self.second, pos, value, size)
                self.assertEqual(self.check(first, second, self.size), 0)


def damaged(command):
    from volumes import digest, invoke, reject

    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory) / "work"
        work.mkdir()
        path = Path(directory) / "damaged.btrfs"
        shutil.copyfile("build/sample.btrfs", path)
        with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            root = struct.unpack_from("<Q", data, (64 << 10) + 80)[0]
            if root > len(data) - 16384 or struct.unpack_from("<Q", data, root + 48)[0] != root:
                raise SystemExit("Expected directly mapped Btrfs root")
            zstd, = [pos for pos in range(0, len(data), 4096) if data[pos:pos+4] == b"\x28\xb5\x2f\xfd"]
        for pos in (64 << 10, 64 << 20, root, zstd):
            with path.open("r+b") as f:
                f.seek(pos)
                old = f.read(1)
                f.seek(pos)
                f.write(bytes([old[0] ^ 1]))
            before = digest(path)
            with path.open("rb") as f:
                reject(invoke(command, work, f.fileno(), script=b"echo unexpected\nexit 0\n"))
            if digest(path) != before:
                raise SystemExit("Damaged sample changed during rejection")
            with path.open("r+b") as f:
                f.seek(pos)
                f.write(old)
    print("PASS damaged Btrfs superblocks, root tree and compressed data rejected without changes")


if __name__ == "__main__":
    if not unittest.main(argv=sys.argv[:1], exit=False).result.wasSuccessful():
        raise SystemExit(1)
    if sys.argv[1:]:
        damaged([str(Path(arg).absolute()) if Path(arg).exists() else arg for arg in sys.argv[1:]])
