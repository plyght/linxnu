import os
import sys
import time
from pathlib import Path

from desktop_commands import WIDTH, require, send_input, type_line
from desktop_session import SIZE
from applications import XApplication, extra_commands, fork_connection
from editor_session import INITIAL, control, document, run
from x11_apps import running

UPDATED = b"new line\n" + INITIAL


def editor_visible(frames):
    count = os.fstat(frames.fileno()).st_size // SIZE
    if not count:
        return False
    offset = (count - 1) * SIZE + 16 + 124 * WIDTH * 4
    pixels = os.pread(frames.fileno(), WIDTH * 36 * 4, offset)
    text = b"".join(pixels[(y * WIDTH + 41) * 4:(y * WIDTH + 130) * 4] for y in range(36))
    return text.count(b"\xff" * 4) > 2200 and text.count(b"\0\0\0\xff") > 90


def edit(root, session, bus, cwd, errors, frames, bash, report):
    require(report.get("xedit"), "The Xedit binary changed")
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
        while document(peer, saving=True) != UPDATED:
            require(time.monotonic() < deadline and running(app), "Xedit did not save the expected text")
        require(app.client is not None and app.client.process.poll() is None, "Xedit closed during the edit")
        require(document(peer, b"notes.txt~") == INITIAL, "The original document backup changed")
        print("PASS another Linux process read the Xedit changes and original backup while the editor was open")
        control(session.seat, "xc")
        deadline = time.monotonic() + 20
        while running(app):
            require(time.monotonic() < deadline, "Xedit did not exit")
        require(app.client.process.poll() == 0 and app.process.poll() == 0, "Xedit or Xwayland failed on exit")
        return {b"notes.txt": UPDATED, b"notes.txt~": INITIAL}


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:], editor=edit, x11=("xedit",))
    print("PASS Xedit document, backup, Linux owner, permissions and contents after a read-only remount")
