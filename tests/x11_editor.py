import os
import shutil
import struct
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from desktop_commands import KEYS, WIDTH, captures, dismiss, require, send_input, type_line
from desktop_session import SIZE
from applications import XApplication, extra_commands, fork_connection
from durability import check_filesystem
from private_bus import session_bus
from session import desktop, filesystem_request, root_handles, root_image, session_owner, shared_root
from shared_root import CWD, call
from volumes import digest
from x11_apps import running

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from media import MountRecord, PREPARED, writable_root

INITIAL = b"Afternoon notes\n"
UPDATED = b"new line\n" + INITIAL


def document(peer, name=b"notes.txt"):
    fd, _ = filesystem_request(peer, 56, CWD, 0, body=name + b"\0")
    if fd == -2:
        return None
    require(fd >= 0, "Cannot open the Linux document")
    try:
        info = call(peer, 80, fd)
        require(struct.unpack_from("<4I", info, 16) == (0o100644, 1, 1100, 1101), "Wrong document permissions")
        count, data = filesystem_request(peer, 63, fd, 128, limit=128)
        require(count == len(data), "Document read failed")
        return data
    finally:
        call(peer, 57, fd)


def editor_visible(frames):
    count = os.fstat(frames.fileno()).st_size // SIZE
    if not count:
        return False
    offset = (count - 1) * SIZE + 16 + 124 * WIDTH * 4
    pixels = os.pread(frames.fileno(), WIDTH * 36 * 4, offset)
    text = b"".join(pixels[(y * WIDTH + 41) * 4:(y * WIDTH + 130) * 4] for y in range(36))
    return text.count(b"\xff" * 4) > 2200 and text.count(b"\0\0\0\xff") > 90


def control(seat, keys):
    for letter in keys:
        send_input(seat, ((1, 29, 1), (1, KEYS[letter], 1), (1, KEYS[letter], 0), (1, 29, 0)))


def edit(root, session, bus, cwd, errors, frames, bash):
    line = extra_commands((("xedit", False),))["xedit"] + b" -geometry 472x712+0+0 /home/linxnu/notes.txt"
    app = XApplication(1, line, bash, root.shell, cwd, errors, bus, session)
    with app.stack, fork_connection(root.shell) as peer:
        require(document(peer) == INITIAL, "Initial document missing")
        deadline = time.monotonic() + 45
        while not editor_visible(frames):
            require(time.monotonic() < deadline and running(app), "Xedit did not display the document")
        frame = os.fstat(frames.fileno()).st_size // SIZE
        send_input(session.seat, ((3, 190, 360),))
        while os.fstat(frames.fileno()).st_size // SIZE <= frame:
            require(time.monotonic() < deadline and running(app), "Xedit did not receive pointer focus")
        type_line(session.seat, "new line", interval=0.025)
        control(session.seat, "xs")
        deadline = time.monotonic() + 20
        while document(peer) != UPDATED:
            require(time.monotonic() < deadline and running(app), "Xedit did not save the expected text")
        require(app.client is not None and app.client.process.poll() is None, "Xedit closed during the edit")
        require(document(peer, b"notes.txt~") == INITIAL, "The original document backup changed")
        print("PASS another Linux process read the Xedit changes and original backup while the editor was open")
        control(session.seat, "xc")
        deadline = time.monotonic() + 20
        while running(app):
            require(time.monotonic() < deadline, "Xedit did not exit")
        require(app.client.process.poll() == 0 and app.process.poll() == 0, "Xedit or Xwayland failed on exit")


def exercise(cwd, image, check, errors, compositor, panel, bash, writer, daemon):
    service = ["/usr/bin/env", "LINXNU_DURABILITY=write", *writer]
    record = MountRecord(uuid4(), cwd.parent / "status")
    report = {}
    with writable_root(root_handles(image), cwd, errors, "linxnu", report, record, service=service,
                       compositor=compositor, panel=panel, x11=("xedit",)) as root:
        with tempfile.TemporaryFile() as frames, session_bus(
                daemon, cwd, errors, identity=session_owner(root, "linxnu")) as bus, desktop(
                    compositor, cwd, None, frames, errors, root=root) as (session, niri):
            stream = captures(frames, niri, latest=True)
            dismiss(session, stream, next(stream))
            edit(root, session, bus, cwd, errors, frames, bash)
            require(niri.poll() is None, "Closing Xedit stopped Niri")
    log = os.pread(errors.fileno(), 1 << 20, 0)
    require(PREPARED in log and b"PASS ext4 write," in log, "Missing writable preflight or clean shutdown")
    record.finish()
    image.close()
    check_filesystem("ext4", check.fileno())
    with shared_root(bash, check, cwd, errors, user="linxnu") as reader:
        require(document(reader.shell) == UPDATED and document(reader.shell, b"notes.txt~") == INITIAL,
                "Document or backup changed after reopening the Linux filesystem")


def run(path, *args):
    require(len(args) >= 5, "Expected Niri, Quickshell, commands, writable service and dbus-daemon")
    commands = [[*args[:-5], Path(binary).resolve()] for binary in args[-5:]]
    with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryFile() as errors, root_image(path) as original:
        cwd = Path(folder) / "work"
        cwd.mkdir()
        before = digest(path)
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as image, open(image.name, "rb") as check:
            os.unlink(image.name)
            shutil.copyfileobj(original, image)
            image.flush()
            os.fsync(image.fileno())
            try:
                exercise(cwd, image, check, errors, *commands)
            except Exception:
                sys.stderr.buffer.write(os.pread(errors.fileno(), 16384, 0))
                raise
        require(not os.listdir(cwd) and before == digest(path), "Host directory or source image changed")
    print("PASS Xedit document, backup, Linux owner, permissions and contents after a read-only remount")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
