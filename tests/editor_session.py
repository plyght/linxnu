import os
import shutil
import struct
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from desktop_commands import KEYS, captures, dismiss, require, send_input
from durability import check_filesystem
from private_bus import session_bus
from session import desktop, filesystem_request, root_handles, root_image, session_owner, shared_root
from shared_root import CWD, call
from volumes import digest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from media import MountRecord, PREPARED, writable_root

INITIAL = b"Afternoon notes\n"


def document(peer, name=b"notes.txt", *, saving=False):
    fd, _ = filesystem_request(peer, 56, CWD, 0, body=name + b"\0")
    if fd == -2:
        return None
    require(fd >= 0, "Cannot open the Linux document")
    try:
        info = call(peer, 80, fd)
        fields = struct.unpack_from("<4I", info, 16)
        if saving and fields == (0o100644, 0, 1100, 1101):
            return document(peer, name)
        require(fields == (0o100644, 1, 1100, 1101), f"Wrong document mode, links, uid or gid {fields}")
        count, data = filesystem_request(peer, 63, fd, 128, limit=128)
        require(count == len(data), "Document read failed")
        return data
    finally:
        call(peer, 57, fd)


def control(seat, keys):
    for letter in keys:
        send_input(seat, ((1, 29, 1), (1, KEYS[letter], 1), (1, KEYS[letter], 0), (1, 29, 0)))


def exercise(editor, x11, cwd, image, check, errors, compositor, panel, bash, writer, daemon, *, after_remount=None):
    service = ["/usr/bin/env", "LINXNU_DURABILITY=write", *writer]
    record = MountRecord(uuid4(), cwd.parent / "status")
    report = {}
    with writable_root(root_handles(image), cwd, errors, "linxnu", report, record, service=service,
                       compositor=compositor, panel=panel, x11=x11) as root:
        with tempfile.TemporaryFile() as frames, session_bus(
                daemon, cwd, errors, identity=session_owner(root, "linxnu")) as bus, desktop(
                    compositor, cwd, None, frames, errors, root=root) as (session, niri):
            stream = captures(frames, niri, latest=True)
            dismiss(session, stream, next(stream))
            expected = editor(root, session, bus, cwd, errors, frames, bash, report)
            require(niri.poll() is None, "Closing the editor stopped Niri")
    log = os.pread(errors.fileno(), 1 << 20, 0)
    require(PREPARED in log and b"PASS ext4 write," in log, "Missing writable preflight or clean shutdown")
    record.finish()
    image.close()
    check_filesystem("ext4", check.fileno())
    with shared_root(bash, check, cwd, errors, user="linxnu") as reader:
        require(expected and all(document(reader.shell, name) == data for name, data in expected.items()),
                "Document or backup changed after reopening the Linux filesystem")
        if after_remount is not None:
            after_remount(reader.shell)
    return log


def run(path, *args, editor, x11=(), after_remount=None, check_session=None):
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
                log = exercise(editor, x11, cwd, image, check, errors, *commands, after_remount=after_remount)
                if check_session is not None:
                    check_session(log)
            except Exception:
                sys.stderr.buffer.write(os.pread(errors.fileno(), 32768, 0))
                raise
        require(not os.listdir(cwd) and before == digest(path), "Host directory or source image changed")
