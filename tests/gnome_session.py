import os
import sys
import time
from pathlib import Path

from desktop_commands import KEYS, WIDTH, require, send_input, type_line
from desktop_session import SIZE
from app_menu import click
from applications import Application, discovered_menu, fork_connection, menu_commands
from editor_session import INITIAL, control, document, run
from file_manager import REVISED, inode
from gtk_editor import UPDATED
from x11_apps import running

FILE_LABEL = (68, 185, 78, 22)
RENAME_FIELD = (54, 285, 100, 24)
FIRST_LINE = (23, 73, 147, 22)


def text_pixels(frames, area):
    count = os.fstat(frames.fileno()).st_size // SIZE
    if not count:
        return b""
    x, y, width, height = area
    start = (count - 1) * SIZE + 16 + y * WIDTH * 4
    rows = os.pread(frames.fileno(), height * WIDTH * 4, start)
    values = b"".join(rows[i + 1:i + width * 4:4] for i in range(x * 4, len(rows), WIDTH * 4))
    if sum(v > 215 for v in values) < width * height // 2 or sum(v < 135 for v in values) < 60:
        return b""
    return values


def wait_text(app, frames, area, description, previous=b""):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and running(app):
        pixels = text_pixels(frames, area)
        if pixels and (not previous or sum(abs(a - b) > 80 for a, b in zip(pixels, previous)) > 100):
            return pixels
    raise AssertionError(f"GTK did not display {description}")


def focused(app, session, client, title):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and running(app):
        windows = session.request("Windows")["Windows"]
        if len(windows) == 1:
            window = windows[0]
            if window["is_focused"] and window["app_id"] == client and title in (window["title"] or ""):
                return window["id"]
    raise AssertionError(f"{client} did not focus {title!r}")


def close(app, session, window):
    require(app.process.poll() is None, "GNOME application exited before verification")
    session.request({"Action": {"CloseWindow": {"id": window}}})
    deadline = time.monotonic() + 30
    while running(app):
        require(time.monotonic() < deadline, "GNOME application did not exit")
    require(app.process.poll() == 0, "GNOME application failed on exit")


def rename(app, session, frames, peer):
    window = focused(app, session, "org.gnome.Nautilus", "Home")
    require(document(peer) == INITIAL and document(peer, REVISED) is None, "Unexpected Linux home contents")
    original = inode(peer, b"notes.txt")
    wait_text(app, frames, FILE_LABEL, "the notes.txt label")
    click(session, 100, 131)
    time.sleep(0.6)
    send_input(session.seat, ((1, 60, 1), (1, 60, 0)))
    wait_text(app, frames, RENAME_FIELD, "the Nautilus rename field")
    control(session.seat, "a")
    type_line(session.seat, REVISED.decode(), interval=0.075)
    deadline = time.monotonic() + 30
    while document(peer, REVISED) != INITIAL:
        require(time.monotonic() < deadline and running(app), "Nautilus did not rename the document")
    require(document(peer) is None and inode(peer, REVISED) == original, "Nautilus changed the file identity")
    print("PASS second Linux process saw the original inode renamed in Nautilus", flush=True)
    close(app, session, window)


def edit(app, session, frames, peer):
    window = focused(app, session, "org.gnome.TextEditor", REVISED.decode())
    require(document(peer, REVISED) == INITIAL, "Missing the renamed document")
    original = wait_text(app, frames, FIRST_LINE, "the original document")
    click(session, 112, 84)
    control(session.seat, "a")
    for char in UPDATED.removesuffix(b"\n").decode():
        code = KEYS[char]
        send_input(session.seat, ((1, code, 1), (1, code, 0)))
        time.sleep(0.075)
    wait_text(app, frames, FIRST_LINE, "the edited document", original)
    deadline = time.monotonic() + 30
    for delay in (3, 6, 21):
        control(session.seat, "s")
        retry = min(deadline, time.monotonic() + delay)
        while time.monotonic() < retry and running(app):
            if document(peer, REVISED) == UPDATED:
                require(document(peer) is None, "Editor restored the old filename")
                print("PASS second Linux process read the exact GNOME Text Editor save", flush=True)
                close(app, session, window)
                return
        require(app.process.poll() is None, "GNOME Text Editor closed during the edit")
    raise AssertionError("GNOME Text Editor did not save the edited document")


def manage(root, session, bus, cwd, errors, frames, bash, report):
    names, extra, _, x11 = discovered_menu(root.shell, bash, report)
    commands = menu_commands(names, writable=True, extra=extra, x11=x11)
    for name in ("nautilus", "gnome-text-editor"):
        require(name in names and name not in x11 and commands.get(name) == b"exec /usr/bin/" + name.encode(),
                f"Missing native Wayland {name} in Apps")
    with fork_connection(root.shell) as peer:
        peer.settimeout(30)
        files = Application(commands["nautilus"], bash, root.shell, cwd, errors, bus, session)
        with files.stack:
            rename(files, session, frames, peer)
        line = commands["gnome-text-editor"] + b" /home/linxnu/" + REVISED
        editor = Application(line, bash, root.shell, cwd, errors, bus, session)
        with editor.stack:
            edit(editor, session, frames, peer)
    return {b"notes.txt": None, REVISED: UPDATED}


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:], editor=manage)
    print("PASS GNOME rename, contents, ownership and permissions after a read-only remount")
