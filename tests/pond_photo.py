import os
import shutil
import struct
import sys
import tempfile
import zlib
from pathlib import Path

from desktop_commands import captures, dismiss, require, type_line
from durability import digest
from foot import focused
from image_viewer import chunk
from launch import desktop_clients
from pond_settings import Preferences
from pond_sidebar import BASE, wait_for
from private_bus import session_bus
from session import desktop, session_owner, shared_root
from shared_root import CWD, call


def install(root):
    prefs = Preferences(root.shell, 1100, True)
    require(prefs.writable and prefs.wallpaper is None, "Expected a disposable home without a wallpaper")
    with prefs.folder(True) as fd:
        require(fd is not None, "Could not create test settings")
    stripe = b"\0" + bytes.fromhex("346af2") * 200 + bytes.fromhex("ffb242") * 200
    header = struct.pack(">IIBBBBB", 400, 300, 8, 2, 0, 0, 0)
    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) +
            chunk(b"IDAT", zlib.compress(stripe * 300, 0)) + chunk(b"IEND", b""))
    settings = b'{"mode":"custom","path":"/home/linxnu/Pond photo.png","url":"file:///unavailable"}\n'
    for name, body in ((b"Pond photo.png\0", data), (b".config/pond-interface/wallpaper.json\0", settings)):
        call(root.shell, 56, CWD, 0o301, 0o600, name)
        try:
            for offset in range(0, len(body), 32768):
                block = body[offset:offset + 32768]
                call(root.shell, 64, body=block, expected=len(block))
            call(root.shell, 82)
        finally:
            call(root.shell, 57)
    require(Preferences(root.shell, 1100, True).wallpaper, "Pond could not read its installed settings")


def render(root, cwd, frames, errors, compositor, panel, bash, daemon):
    def picture(frame):
        return all(frame.count(bytes.fromhex(color)) > 1000 for color in ("f26a34ff", "42b2ffff"))

    with session_bus(daemon, cwd, errors, identity=session_owner(root, "linxnu")) as bus, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri, latest=True)
        dismiss(session, stream, next(stream))
        with desktop_clients(session, root, bus, cwd, errors, bash, [*panel, "--pond-sidebar"]) as (qs, shell):
            focused(session, qs, shell, "org.quickshell", 1)
            frame = wait_for(session, stream, BASE, picture, "Missing the mounted custom PNG behind Pond")
            type_line(session.seat, 'test -r "$HOME/Pond photo.png" && exit 23; exit 24')
            require(shell.wait(timeout=45) == 23 and qs.poll() is None and niri.poll() is None, "Wrong Linux home")
            print("PASS Pond displayed the custom PNG from the same Linux home as Bash", flush=True)
            return frame


def run(path, *args):
    require(len(args) >= 5, "Expected the compositor, panel, Linux root, bus and fixture writer")
    compositor, panel, bash, daemon, writer = [[*args[:-5], Path(p).resolve()] for p in args[-5:]]
    with tempfile.TemporaryDirectory() as folder, path.open("rb") as source, tempfile.TemporaryFile() as errors, \
            tempfile.TemporaryFile() as frames:
        work = Path(folder) / "work"
        work.mkdir()
        original = digest(source.fileno())
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as image, open(image.name, "rb") as check:
            os.unlink(image.name)
            shutil.copyfileobj(source, image)
            image.flush()
            service = ["/usr/bin/env", "LINXNU_DURABILITY=write", *writer]
            with shared_root(service, image, work, errors, user="linxnu") as root:
                install(root)
            image.close()
            prepared = digest(check.fileno())
            require(prepared != original, "Missing test home setup")
            with shared_root(bash, check, work, errors, user="linxnu") as root:
                render(root, work, frames, errors, compositor, panel, bash, daemon)
            require(not os.listdir(work) and digest(check.fileno()) == prepared and digest(source.fileno()) == original,
                    "Reading Pond settings changed the Linux root or Mac directory")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
