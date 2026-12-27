import json
import os
import re
import sys
import time
from pathlib import Path

from desktop_commands import KEYS, WIDTH, require, send_input, type_line
from desktop_session import HEIGHT, SIZE
from app_menu import click
from applications import Application, discovered_menu, fork_connection, menu, menu_commands
from editor_session import INITIAL, control, document, run
from file_manager import REVISED, inode
from gtk_editor import UPDATED
from shared_root import CWD, call
from sqlite_session import TAGS, check_databases, transaction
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


def focused(app, session, client, title, browser=None):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and running(app):
        windows = session.request("Windows")["Windows"]
        if len(windows) != (1 if browser is None else 2):
            continue
        if browser is not None and not any(w["id"] == browser and w["app_id"] == "org.gnome.Nautilus" and
                                           not w["is_focused"] for w in windows):
            continue
        for window in windows:
            if window["is_focused"] and window["app_id"] == client and title in (window["title"] or ""):
                return window
    raise AssertionError(f"{client} did not focus {title!r}")


def close(app, session, window):
    require(app.process.poll() is None, "GNOME application exited before verification")
    session.request({"Action": {"CloseWindow": {"id": window}}})
    deadline = time.monotonic() + 60
    while running(app):
        require(time.monotonic() < deadline, "GNOME application did not exit")
    require(app.process.poll() == 0, "GNOME application failed on exit")


def rename(app, session, frames, peer):
    window = focused(app, session, "org.gnome.Nautilus", "Home")
    require(document(peer) == INITIAL and document(peer, REVISED) is None, "Unexpected Linux home contents")
    original = inode(peer, b"notes.txt")
    label = wait_text(app, frames, FILE_LABEL, "the notes.txt label")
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
    wait_text(app, frames, FILE_LABEL, "the revised.txt label", label)
    return window["id"]


def open_document(app, session, browser):
    require(focused(app, session, "org.gnome.Nautilus", "Home")["id"] == browser,
            "Original Nautilus window closed after rename")
    click(session, 100, 131)
    send_input(session.seat, ((1, 28, 1), (1, 28, 0)))
    editor = focused(app, session, "org.gnome.TextEditor", REVISED.decode(), browser)
    require(editor["layout"]["pos_in_scrolling_layout"] == [2, 1], "Editor did not open next to Nautilus")
    print("PASS Enter in Nautilus opened revised.txt in GNOME Text Editor", flush=True)
    return editor


def edit(app, session, frames, peer, window):
    width, height = window["layout"]["window_size"]
    gap = (HEIGHT - height) // 2
    offset = WIDTH - width - 2 * gap
    x, y, w, h = FIRST_LINE
    area = (x + offset, y, w, h)
    require(offset >= WIDTH // 3 and x + offset + w <= WIDTH, "Unexpected GNOME editor geometry")
    require(document(peer, REVISED) == INITIAL, "Missing the renamed document")
    original = wait_text(app, frames, area, "the original document")
    click(session, 112 + offset, 84)
    control(session.seat, "a")
    for char in UPDATED.removesuffix(b"\n").decode():
        code = KEYS[char]
        send_input(session.seat, ((1, code, 1), (1, code, 0)))
        time.sleep(0.075)
    wait_text(app, frames, area, "the edited document", original)
    deadline = time.monotonic() + 30
    for delay in (3, 6, 21):
        control(session.seat, "s")
        retry = min(deadline, time.monotonic() + delay)
        while time.monotonic() < retry and running(app):
            if document(peer, REVISED, saving=True) == UPDATED:
                require(document(peer) is None, "Editor restored the old filename")
                print("PASS second Linux process read the exact GNOME Text Editor save", flush=True)
                return
        require(app.process.poll() is None, "Nautilus closed during the edit")
    raise AssertionError("GNOME Text Editor did not save the edited document")


def manage(root, session, bus, cwd, errors, frames, bash, report):
    names, extra, _, x11 = discovered_menu(root.shell, bash, report)
    commands = menu_commands(names, writable=True, extra=extra, x11=x11)
    for name in ("nautilus", "gnome-text-editor"):
        require(name in names and name not in x11 and commands.get(name) == b"exec /usr/bin/" + name.encode(),
                f"Missing native Wayland {name} in Apps")
    with fork_connection(root.shell) as peer, menu(
            names, bash, root, cwd, errors, bus, session, writable=True, extra=extra, x11=x11) as panel:
        peer.settimeout(30)
        require(panel is not None, "Missing GNOME application menu")
        panel.settimeout(10)
        with panel.makefile("rb") as stream:
            entries = json.loads(stream.readline(65537))
        visible = {item if isinstance(item, str) else item[0] for item in entries}
        require({"nautilus", "gnome-text-editor"} <= visible, "Missing GNOME document handlers in Apps")
        call(peer, 437, CWD, 0o4000, 5, TAGS + b"\0", expected=-2)
        association = b"[Default Applications]\ntext/plain=org.gnome.TextEditor.desktop;\n"
        call(peer, 34, CWD, 0o700, body=b".config\0")
        call(peer, 56, CWD, 0o301, 0o600, b".config/mimeapps.list\0")
        call(peer, 64, body=association, expected=len(association))
        call(peer, 57)
        files = Application(commands["nautilus"], bash, root.shell, cwd, errors, bus, session)
        with files.stack:
            browser = rename(files, session, frames, peer)
            editor = open_document(files, session, browser)
            edit(files, session, frames, peer, editor)
            require(focused(files, session, "org.gnome.TextEditor", REVISED.decode(), browser)["id"] == editor["id"],
                    "The original editor lost focus or closed during the save")
            session.request({"Action": {"CloseWindow": {"id": editor["id"]}}})
            require(focused(files, session, "org.gnome.Nautilus", "Home")["id"] == browser,
                    "Closing the editor affected Nautilus")
            close(files, session, browser)
    transaction(root, bash, cwd, errors)
    return {b"notes.txt": None, REVISED: UPDATED}


def graphics(log):
    apps = sorted(re.findall(rb"GTK GLES completed /usr/bin/([^\n]+)", log))
    require(apps == [b"gnome-text-editor", b"nautilus"], "Both GNOME applications must complete with GLES")
    metal = sys.platform == "darwin"
    renderer = b"ANGLE Metal Renderer" if metal else b"llvmpipe"
    displays = re.findall(rb"Wayland GLES renderer (.+)", log)
    reports = re.findall(rb"Wayland EGL shared buffers (\d+) submitted, (\d+) released, "
                         rb"(\d+) callbacks, (\d+) peak in flight, (\d+) cancelled on unmap", log)
    windows = re.findall(rb"App EGL submitted (\d+) BGRA bytes, (\d+) frames at (\d+)x(\d+)", log)
    require(len(displays) == len(windows) + 1 and all(renderer in name for name in displays) and
            len(reports) == len(windows) >= 3, "Missing renderer, GNOME window or rename popover")
    counts = []
    for report in reports:
        sent, released, done, peak, cancelled = map(int, report)
        require(sent == released == done + cancelled and cancelled <= 1 and 1 <= peak <= min(sent, 2),
                "Incomplete GTK buffer retirement")
        counts.append(sent)
    require(sorted(counts) == sorted(int(w[1]) for w in windows) and all(int(w[0]) for w in windows),
            "Mismatched GTK frame counts")
    total = sum(counts)
    size = sum(int(w[0]) for w in windows)
    if metal:
        transfers = re.findall(rb"App Metal shared memory (\d+) GPU transfers, (\d+) CPU copies, "
                               rb"(\d+)/(\d+) pools verified", log)
        require(len(transfers) == 2 and all(int(a) and not int(b) and not int(c) and int(d)
                                            for a, b, c, d in transfers) and
                sum(int(row[0]) for row in transfers) == total, "Missing GTK GPU transfers or CPU fallback")
        for stage, expected in ((b"App export", 2), (b"import", 1)):
            rows = re.findall(rb"Metal " + stage + rb" (\d+) submitted, (\d+) deferred, (\d+) completed", log)
            require(len(rows) == expected and all(a == b == c for a, b, c in rows)
                    and sum(int(row[0]) for row in rows) == total, "Incomplete GTK Metal transfer")
        imported = re.findall(rb"Niri Metal transfers (\d+) snapshots, (\d+) pools, (\d+) BGRA bytes", log)
        require(len(imported) == 1 and tuple(map(int, imported[0])) ==
                (total, sum(int(row[3]) for row in transfers), size), "Niri missed a GTK Metal frame")
    else:
        uploads = re.findall(rb"Niri shared uploads (\d+) Metal snapshots, (\d+) native uploads, "
                             rb"(\d+)/(\d+) pools verified, (\d+) bytes matched", log)
        require(len(uploads) == 1 and tuple(map(int, uploads[0])) ==
                (0, total, int(uploads[0][3]), int(uploads[0][3]), size) and int(uploads[0][3]) >= len(windows),
                "Niri missed a GTK reference frame")
    print(f"PASS GTK 4 Nautilus and Text Editor on {renderer.decode()}, "
          f"{total} frames, {size} bytes across {len(windows)} windows")


if __name__ == "__main__":
    args = sys.argv[2:]
    gl = args[:1] == ["--gtk-gl"]
    if gl:
        args.pop(0)
        if sys.platform == "darwin":
            os.environ["LINXNU_METAL_UPLOAD"] = "required"
        else:
            os.environ.update(LINXNU_METAL_UPLOAD="verify", LINXNU_APP_TRANSFER="verify", LINXNU_METAL_PIPELINE="1")
    run(Path(sys.argv[1]), *args, editor=manage, after_remount=check_databases,
        check_session=graphics if gl else None)
    print("PASS GNOME rename, contents, ownership and permissions after a read-only remount")
