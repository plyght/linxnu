import os
import struct
import sys
import time
from pathlib import Path

from desktop_commands import WIDTH, require, send_input, type_line
from desktop_session import SIZE
from applications import Application, discovered_menu, fork_connection, menu, menu_commands
from editor_session import INITIAL, control, document, run
from session import filesystem_request
from shared_root import CWD, call
from gtk_editor import UPDATED
from x11_apps import running

REVISED = b"revised.txt"


def inode(peer, path):
    fd, _ = filesystem_request(peer, 56, CWD, 0, body=path + b"\0")
    require(fd >= 0, "Missing Linux document")
    try:
        return struct.unpack_from("<QQ", call(peer, 80, fd))
    finally:
        call(peer, 57, fd)


def label(frames):
    count = os.fstat(frames.fileno()).st_size // SIZE
    if not count:
        return False
    offset = (count - 1) * SIZE + 16 + 178 * WIDTH * 4
    rows = os.pread(frames.fileno(), WIDTH * 18 * 4, offset)
    text = b"".join(rows[(y * WIDTH + 179) * 4:(y * WIDTH + 266) * 4] for y in range(18))
    return text.count(b"\xff" * 4) > 940 and text.count(b"\0\0\0\xff") > 16


def manage(root, session, bus, cwd, errors, frames, bash, report):
    names, extra, _, x11 = discovered_menu(root.shell, bash, report)
    commands = menu_commands(names, writable=True, extra=extra, x11=x11)
    require(commands.get("pcmanfm") == b"exec /usr/bin/pcmanfm" and "pcmanfm" not in x11,
            "Missing the Wayland file manager in Apps")
    app = Application(commands["pcmanfm"], bash, root.shell, cwd, errors, bus, session)

    def focused(title, count, client="pcmanfm"):
        deadline = time.monotonic() + 60
        while running(app) and time.monotonic() < deadline:
            windows = session.request("Windows")["Windows"]
            if len(windows) == count:
                for window in windows:
                    if window["app_id"] == client and window["is_focused"] and window["title"] == title:
                        return window["id"]
        raise AssertionError(f"File manager did not focus {title!r}")

    with app.stack, fork_connection(root.shell) as peer, menu(
            names, bash, root, cwd, errors, bus, session, writable=True, extra=extra, x11=x11) as panel:
        require(panel is not None and b'"l3afpad"' in panel.recv(16384), "Missing the installed editor in Apps")
        require(document(peer) == INITIAL and document(peer, REVISED) is None, "Unexpected home contents")
        original = inode(peer, b"notes.txt")
        browser = focused("linxnu", 1)
        deadline = time.monotonic() + 20
        while not label(frames):
            require(time.monotonic() < deadline and running(app), "File manager did not list notes.txt")
        send_input(session.seat, ((3, 218, 152), (1, 272, 1), (1, 272, 0), (1, 60, 1), (1, 60, 0)))
        focused("Rename File", 2)
        control(session.seat, "a")
        type_line(session.seat, REVISED.decode(), interval=0.035)
        deadline = time.monotonic() + 20
        while document(peer, REVISED) != INITIAL:
            require(time.monotonic() < deadline and running(app), "File manager did not rename the document")
        require(document(peer) is None and inode(peer, REVISED) == original, "Rename changed file identity")
        require(focused("linxnu", 1) == browser, "Original file manager window closed")
        print("PASS second Linux process saw the same inode under the new name in the open desktop", flush=True)
        send_input(session.seat, ((3, 218, 152), (1, 272, 1), (1, 272, 0), (1, 28, 1), (1, 28, 0)))
        editor = focused("revised.txt", 2, "l3afpad")
        control(session.seat, "a")
        type_line(session.seat, "edited in linux", interval=0.035)
        control(session.seat, "s")
        deadline = time.monotonic() + 25
        while document(peer, REVISED) != UPDATED:
            require(time.monotonic() < deadline and running(app), "Editor did not update the renamed document")
        print("PASS opening the renamed file in PCManFM started L3afpad and edited the mounted document", flush=True)
        session.request({"Action": {"CloseWindow": {"id": editor}}})
        require(focused("linxnu", 1) == browser, "Closing the editor affected the file manager")
        session.request({"Action": {"CloseWindow": {"id": browser}}})
        deadline = time.monotonic() + 30
        while running(app):
            require(time.monotonic() < deadline, "File manager did not exit")
        require(app.process.poll() == 0, "File manager failed on exit")
        return {REVISED: UPDATED, b"notes.txt": None}


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:], editor=manage)
    print("PASS file manager rename, ownership and contents after a read-only remount")
