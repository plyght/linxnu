import base64
import json
import os
import socket
import struct
import sys
import tempfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from pond_wallpaper import _path, _png, wallpaper

HOME = b"/home/linxnu"
PHOTO = "Pictures/Blue sky \u2600.png"


def check(ok):
    if not ok:
        raise ValueError("Pond wallpaper check failed")


def reject(fn, *args):
    try:
        fn(*args)
    except (ValueError, zlib.error):
        return
    raise ValueError("Invalid Pond wallpaper accepted")


def config(path):
    return json.dumps({"mode": "custom", "path": path, "url": "file://" + path}).encode()


def chunk(name, data=b""):
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))


def image(width, height, compressed, *, color=2, depth=8, extra=b""):
    header = struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + extra +
            chunk(b"IDAT", compressed[:3]) + chunk(b"IDAT", compressed[3:]) + chunk(b"IEND"))


def png_checks():
    pattern = b"\0\x11\x22\x33"
    pixels = zlib.compress(pattern)
    base = image(1, 1, pixels)
    tagged = image(1, 1, pixels, extra=chunk(b"tEXt", b"Author\0Test"))
    check(_png(base) == _png(tagged) == "data:image/png;base64," + base64.b64encode(base).decode())
    palette = chunk(b"PLTE", b"\x11\x22\x33") + chunk(b"tRNS", b"\x80")
    indexed = image(1, 1, zlib.compress(b"\0\0"), color=3, depth=1, extra=palette)
    check(base64.b64decode(_png(indexed).split(",")[1]) == indexed)
    for bad in (b"", base[:-1], base + b"extra", base[:-1] + bytes([base[-1] ^ 1]), image(1, 1, pixels[:-1]),
                image(1, 1, pixels * 2), image(1, 1, zlib.compress(b"\x05abc")), image(1, 1, b"garbage"),
                image(1, 1, pixels, extra=chunk(b"acTL")), image(1, 1, pixels, extra=chunk(b"ABCD")),
                image(1, 1, pixels, depth=2), image(1, 1, pixels, color=3), image(1, 1, pixels, color=5),
                image(1, 1, zlib.compress(b"\0" * 100000)), image(0, 1, pixels), image(8193, 1, pixels),
                image(8192, 8192, pixels), image(1, 2, pixels), image(1, 1, pixels, extra=chunk(b"tRNS", b"x"))):
        reject(_png, bad)
    for path in ("", "Pictures/test", "/home/linxnu2/file", "/tmp/file", "file:///home/linxnu/test",
                 "/home/linxnu/../file", "/home/linxnu//file", "/home/linxnu/file\0.png", "/home/linxnu/./file"):
        reject(_path, config(path), HOME)
    for bad in (b"{}", b"[]", b"null", b"{", b'{"mode":"dynamic"}', b'{"mode":"custom","path":null}'):
        reject(_path, bad, HOME)


def serve(peer, home, config_fd, foreign_owner, other_device):
    header = struct.Struct("<QqQQQQQ")
    opened = set()
    try:
        with peer.makefile("rb") as stream:
            while raw := stream.read(header.size):
                nr, fd, value, offset, _, _, size = header.unpack(raw)
                body = stream.read(size)
                result, data = 0, b""
                try:
                    if nr == 175:
                        result = 1100
                    elif nr == 0x10001:
                        data = b"linxnu\0"
                    elif nr == 17:
                        data = HOME + b"\0"
                        result = len(data)
                    elif nr == 56:
                        check((fd == -100 and body == b".\0") or fd in opened)
                        check(body.endswith(b"\0") and b"/" not in body and body != b"..\0")
                        check(value in (0o104000, 0o144000))
                        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
                        if value & 0o40000:
                            flags |= os.O_DIRECTORY
                        result = os.open(body[:-1], flags, dir_fd=home if fd == -100 else fd)
                        opened.add(result)
                    elif nr == 80:
                        check(fd == config_fd or fd in opened)
                        info = os.fstat(fd)
                        data = bytearray(128)
                        owner = 1101 if info.st_ino == foreign_owner else 1100
                        device = info.st_dev + (info.st_ino == other_device)
                        struct.pack_into("<QQIII", data, 0, device, info.st_ino, info.st_mode, info.st_nlink, owner)
                        struct.pack_into("<Q", data, 48, info.st_size)
                    elif nr == 67:
                        check(fd in opened and 0 < value <= 32768)
                        data = os.pread(fd, value, offset)
                        result = len(data)
                    elif nr == 57:
                        opened.remove(fd)
                        os.close(fd)
                    else:
                        raise ValueError("Unexpected wallpaper file request")
                except OSError as error:
                    result = -error.errno
                peer.sendall(struct.pack("<qQ", result, len(data)) + data)
        check(not opened)
    finally:
        for fd in opened:
            os.close(fd)


def mounted(folder, config_fd, home):
    path = folder / PHOTO
    path.parent.mkdir(mode=0o700)
    pixels = zlib.compress((b"\x01" + b"abc" * 512) * 100, 0)
    data = image(512, 100, pixels)
    path.write_bytes(data)
    path.chmod(0o600)
    settings = folder / ".config/pond-interface/wallpaper.json"
    invalid = (folder / "other-owner", folder / "other-filesystem")
    for file in invalid:
        file.write_bytes(data)
        file.chmod(0o600)
    client, peer = socket.socketpair()
    with ThreadPoolExecutor(max_workers=1) as pool, peer:
        worker = pool.submit(serve, peer, home, config_fd, *(file.stat().st_ino for file in invalid))
        with client:
            check(wallpaper(client, 1100, config_fd) is None)
            for file in invalid:
                settings.write_bytes(config("/home/linxnu/" + file.name))
                settings.chmod(0o600)
                check(wallpaper(client, 1100, config_fd) is None)
            settings.write_bytes(config("/home/linxnu/" + PHOTO))
            check(wallpaper(client, 1100, config_fd) == _png(data))
            check(wallpaper(client, 1101, config_fd) is None)
            path.chmod(0o666)
            check(wallpaper(client, 1100, config_fd) is None)
            path.chmod(0o600)
            alias = path.with_name("other")
            os.link(path, alias)
            check(wallpaper(client, 1100, config_fd) is None)
            alias.unlink()
            path.rename(alias)
            path.symlink_to(alias)
            check(wallpaper(client, 1100, config_fd) is None)
            path.unlink()
            alias.rename(path)
            path.parent.rename(folder / "original")
            path.parent.symlink_to(folder / "original", target_is_directory=True)
            check(wallpaper(client, 1100, config_fd) is None)
        worker.result()


def offline():
    png_checks()
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        config_dir = home / ".config/pond-interface"
        config_dir.parent.mkdir(mode=0o700)
        config_dir.mkdir(mode=0o700)
        root = os.open(home, os.O_DIRECTORY)
        try:
            fd = os.open(config_dir, os.O_DIRECTORY)
            try:
                mounted(home, fd, root)
            finally:
                os.close(fd)
        finally:
            os.close(root)
    print("PASS custom Pond wallpaper, bounded PNG, mounted file reads, ownership and links")


if __name__ == "__main__":
    offline()
