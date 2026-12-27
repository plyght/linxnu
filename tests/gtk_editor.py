import os
import sys
import time
from pathlib import Path

from desktop_commands import WIDTH, require, type_line
from desktop_session import SIZE
from applications import Application, discovered_menu, fork_connection, menu_commands
from editor_session import INITIAL, control, document, run
from x11_apps import running

UPDATED = b"edited in linux\n"


def visible(frames):
    count = os.fstat(frames.fileno()).st_size // SIZE
    if not count:
        return False
    offset = (count - 1) * SIZE + 16 + 80 * WIDTH * 4
    rows = os.pread(frames.fileno(), WIDTH * 27 * 4, offset)
    line = b"".join(rows[(y * WIDTH + 19) * 4:(y * WIDTH + 180) * 4] for y in range(25))
    return line.count(b"\xff" * 4) > 2400 and line.count(b"\0\0\0\xff") > 25


def edit(root, session, bus, cwd, errors, frames, bash, report):
    names, extra, _, x11 = discovered_menu(root.shell, bash, report)
    commands = menu_commands(names, writable=True, extra=extra, x11=x11)
    require(commands.get("l3afpad") == b"exec /usr/bin/l3afpad" and "l3afpad" not in x11,
            "Missing the native Wayland GTK editor in Apps")
    line = commands["l3afpad"] + b" /home/linxnu/notes.txt"
    app = Application(line, bash, root.shell, cwd, errors, bus, session)
    with app.stack, fork_connection(root.shell) as peer:
        require(document(peer) == INITIAL, "Missing the original document")
        deadline = time.monotonic() + 60
        while not visible(frames):
            require(time.monotonic() < deadline and running(app), "GTK did not display the document")
        window, = session.request("Windows")["Windows"]
        require(window["app_id"] == "l3afpad" and "notes.txt" in window["title"] and window["is_focused"],
                "The GTK editor did not open the Linux document")
        control(session.seat, "a")
        type_line(session.seat, "edited in linux", interval=0.035)
        control(session.seat, "s")
        deadline = time.monotonic() + 25
        while document(peer, saving=True) != UPDATED:
            require(time.monotonic() < deadline and running(app), "GTK did not update the mounted file")
        require(app.process.poll() is None, "GTK closed during the edit")
        print("PASS another Linux process read the GTK edit while the application was open", flush=True)
        session.request({"Action": {"CloseWindow": {"id": window["id"]}}})
        deadline = time.monotonic() + 30
        while running(app):
            require(time.monotonic() < deadline, "GTK did not exit")
        require(app.process.poll() == 0, "GTK failed on exit")
        return {b"notes.txt": UPDATED}


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:], editor=edit)
    print("PASS GTK document, owner, permissions and contents after a read-only remount")
