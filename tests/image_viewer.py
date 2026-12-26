import base64
import os
import struct
import sys
import tempfile
import time
import zlib
from pathlib import Path

from desktop_commands import captures, dismiss, locked, require
from nested import send_input
from private_bus import session_bus
from session import command_stream, desktop, root_image, session_owner, shared_root
from volumes import digest


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def sample():
    stripe = b"\0" + bytes.fromhex("346af2") * 100 + bytes.fromhex("ffb242") * 100
    header = struct.pack(">IIBBBBB", 200, 150, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) +
            chunk(b"IDAT", zlib.compress(stripe * 150)) + chunk(b"IEND", b""))


def colors(stream, shell, *, actual_size=False):
    deadline = time.monotonic() + 55
    for frame in stream:
        counts = [frame.count(bytes.fromhex(color)) for color in ("f26a34ff", "42b2ffff")]
        if actual_size:
            if min(counts) >= 12500 and max(counts) <= 15100:
                return counts
        elif min(counts) > 25000:
            return counts
        require(shell.poll() is None and time.monotonic() < deadline, f"Unexpected image color counts {counts}")


def exercise(image, cwd, frames, errors, compositor, bash, daemon):
    with shared_root(bash, image, cwd, errors, user="linxnu") as root, session_bus(
            daemon, cwd, errors, identity=session_owner(root, "linxnu")) as bus, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri, latest=True)
        dismiss(session, stream, next(stream))
        with command_stream(bash, root, cwd, errors, bus=bus, compositor=session) as (channel, shell):
            encoded = base64.b64encode(sample())
            channel.sendall(b"set -e\nprintf '%s' " + encoded + b" | base64 -d > '/tmp/two colors.png'\n"
                            b"weston-image '/tmp/two colors.png'\n"
                            b"test -O '/tmp/two colors.png' && exit 41\nexit 42\n")
            fitted = colors(stream, shell)
            window, = session.request("Windows")["Windows"]
            require(window["app_id"] == "org.freedesktop.weston.wayland-image" and window["is_focused"] and
                    window["title"] == "Wayland Image - two colors.png", "Expected the installed image viewer")
            send_input(session.seat, [(1, 2, 1), (1, 2, 0)])
            actual = colors(stream, shell, actual_size=True)
            session.request({"Action": {"CloseWindow": {"id": window["id"]}}})
            require(shell.wait(timeout=35) == 41 and niri.poll() is None, "Viewer or Bash failed on close")
            require(not session.request("Windows")["Windows"], "Viewer survived the close request")
            print(f"PASS Wayland image viewer, scaled color pixels {fitted}, original size {actual}")


def run(path, *args):
    require(len(args) >= 3, "Expected Niri, installed Bash and dbus-daemon")
    commands = [[*args[:-3], Path(program).resolve()] for program in args[-3:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        with root_image(path) as image:
            before = digest(path)
            try:
                exercise(image, cwd, frames, errors, *commands)
            except Exception:
                sys.stderr.buffer.write(os.pread(errors.fileno(), 16384, 0))
                raise
            locked(path)
        log = os.pread(errors.fileno(), 1 << 20, 0)
        require(log.count(b" unmounted, ") == 1 and before == digest(path) and not os.listdir(cwd),
                "Viewer modified the Linux root, left host files or failed to unmount")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
