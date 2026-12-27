import os
import select
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from desktop_commands import WIDTH, require, send_input, type_line
from desktop_session import SIZE
from app_menu import click
from applications import Application, discovered_menu, fork_connection, menu, menu_commands
from editor_session import INITIAL, control, document, run
from file_export import exports, file_channel
from finder_drop import remounted, transfer
from session import filesystem_request, session_owner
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
        return None
    offset = (count - 1) * SIZE + 16 + 178 * WIDTH * 4
    rows = os.pread(frames.fileno(), WIDTH * 16 * 4, offset)
    text = b"".join(rows[(y * WIDTH + 180) * 4:(y * WIDTH + 260) * 4] for y in range(16))
    red = text[2::4]
    selected = sum(b - r > 100 for b, r in zip(text[0::4], red)) > 620
    if not selected and sum(r > 240 for r in red) <= 720:
        return None
    ink = bytes(r > 154 if selected else r < 128 for r in red)
    if 100 <= sum(ink) <= 430:
        return ink, selected
    return None


def edges(ink):
    columns = [x for x in range(80) if any(ink[x::80])]
    return columns[0], columns[-1]


def wait_label(app, frames, previous=None, *, selected=None, match=None):
    deadline = time.monotonic() + 30
    original = edges(previous) if previous is not None else None
    last = "no readable label"
    while running(app) and time.monotonic() < deadline:
        state = label(frames)
        if state is not None:
            ink, active = state
            left, right = edges(ink)
            changed = original is None or (left < original[0] and right > original[1] and
                                           sum(a != b for a, b in zip(ink, previous)) > 100)
            same = match is None or sum(a != b for a, b in zip(ink, match)) <= 100
            last = f"columns {left}..{right}, selected={active}, renamed={changed}, matches={same}"
            if changed and same and (selected is None or active == selected):
                return ink, active
        time.sleep(0.04)
    raise AssertionError(f"PCManFM expected selected={selected}, original columns {original}, last frame had {last}")


def enter_target(session):
    for x, y in ((236, 151), (278, 148), (390, 100), (560, 95), (800, 70), (955, 36), (969, 36)):
        send_input(session.seat, ((3, x, y),))
        time.sleep(0.35)


def drop_request(mac, session):
    number = struct.pack("<I", 1)
    mac.settimeout(12)
    mac.sendall(b"A" + number)
    enter_target(session)
    require(mac.recv(512) == b"R" + number + b"notes.txt", "Missing the selected Linux file")
    source, sink = socket.socketpair()
    with source, sink:
        source.settimeout(12)
        require(socket.send_fds(mac, [b"P" + number], [sink.fileno()]) == 5, "File promise was lost")
        sink.close()
        require(not select.select([source], [], [], 0.2)[0], "File contents released before drop")
        send_input(session.seat, ((1, 272, 0),))
        with source.makefile("rb") as stream:
            require(stream.read(512) == struct.pack("<Q", len(INITIAL)) + INITIAL + b"D",
                    "Finder stream did not match the original file")
    print("PASS PCManFM offered one name and sent the exact bytes only after the Wayland drop", flush=True)


def drop_promise(mac, session):
    fd = mac.fileno()
    with tempfile.TemporaryDirectory() as folder, subprocess.Popen(
            [Path("build/test-file-promise").resolve(), str(fd)], cwd=folder, pass_fds=[fd],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as app:
        try:
            require(select.select([app.stdout], [], [], 10)[0] and app.stdout.read(1) == b"A", "Drag not armed")
            enter_target(session)
            require(select.select([app.stdout], [], [], 12)[0] and app.stdout.read(1) == b"R", "No Mac file promise")
            require(not os.listdir(folder), "Unexpected Mac file before the drop")
            send_input(session.seat, ((1, 272, 0),))
            app.communicate(input=b"D", timeout=24)
            require(app.returncode == 0 and os.listdir(folder) == ["notes.txt"], "File promise failed")
            result = Path(folder) / "notes.txt"
            require(result.read_bytes() == INITIAL and result.stat().st_mode & 0o777 == 0o600,
                    "Wrong contents or permissions for the promised file")
        finally:
            if app.poll() is None:
                app.kill()
    print("PASS PCManFM through the mounted home to an AppKit file promise with exact bytes and mode 0600", flush=True)


def drag_file(root, session, peer):
    identity = session_owner(root, "linxnu")
    with file_channel(True) as (listener, mac), exports(session, root.shell, identity, listener):
        send_input(session.seat, ((3, 218, 151),))
        time.sleep(0.25)
        send_input(session.seat, ((1, 272, 1),))
        time.sleep(0.25)
        (drop_promise if sys.platform == "darwin" else drop_request)(mac, session)
        require(document(peer) == INITIAL, "Copy operation changed the Linux file")


def manage(root, session, bus, cwd, errors, frames, bash, report):
    names, extra, _, x11 = discovered_menu(root.shell, bash, report)
    commands = menu_commands(names, writable=True, extra=extra, x11=x11)
    require(commands.get("pcmanfm") == b"exec /usr/bin/pcmanfm" and "pcmanfm" not in x11,
            "Missing the Wayland file manager in Apps")
    app = Application(commands["pcmanfm"], bash, root.shell, cwd, errors, bus, session)

    def focused(title, count, client="pcmanfm"):
        deadline = time.monotonic() + 60
        windows = []
        while running(app) and time.monotonic() < deadline:
            windows = session.request("Windows")["Windows"]
            if len(windows) == count:
                for window in windows:
                    if window["app_id"] == client and window["is_focused"] and window["title"] == title:
                        return window["id"]
        visible = [(w["app_id"], w["title"], w["is_focused"]) for w in windows]
        raise AssertionError(f"File manager did not focus {title!r} among {visible!r}")

    with app.stack, fork_connection(root.shell) as peer, menu(
            names, bash, root, cwd, errors, bus, session, writable=True, extra=extra, x11=x11) as panel:
        require(panel is not None and b'"l3afpad"' in panel.recv(16384), "Missing the installed editor in Apps")
        require(document(peer) == INITIAL and document(peer, REVISED) is None, "Unexpected home contents")
        original = inode(peer, b"notes.txt")
        browser = focused("linxnu", 1)
        initial, _ = wait_label(app, frames)
        drag_file(root, session, peer)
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
        revised, selected = wait_label(app, frames, initial)
        if selected:
            click(session, 320, 240)
            wait_label(app, frames, initial, selected=False, match=revised)
        click(session, 218, 152)
        wait_label(app, frames, initial, selected=True, match=revised)
        send_input(session.seat, ((1, 28, 1), (1, 28, 0)))
        editor = focused("revised.txt", 2, "l3afpad")
        control(session.seat, "a")
        type_line(session.seat, "edited in linux", interval=0.035)
        control(session.seat, "s")
        deadline = time.monotonic() + 25
        while document(peer, REVISED, saving=True) != UPDATED:
            require(time.monotonic() < deadline and running(app), "Editor did not update the renamed document")
        print("PASS opening the renamed file in PCManFM started L3afpad and edited the mounted document", flush=True)
        session.request({"Action": {"CloseWindow": {"id": editor}}})
        require(focused("linxnu", 1) == browser, "Closing the editor affected the file manager")
        session.request({"Action": {"CloseWindow": {"id": browser}}})
        deadline = time.monotonic() + 30
        while running(app):
            require(time.monotonic() < deadline, "File manager did not exit")
        require(app.process.poll() == 0, "File manager failed on exit")
        transfer(root, peer)
        return {REVISED: UPDATED, b"notes.txt": None}


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:], editor=manage, after_remount=remounted)
    print("PASS file manager rename, ownership and contents after a read-only remount")
