import contextlib
import os
import re
import select
import socket
import sys
import tempfile
import time
from pathlib import Path

from desktop_commands import WIDTH, captures, dismiss, locked, require, send_input
from desktop_session import SIZE
from applications import XApplication, discovered_menu, fork_connection, menu_commands
from launch import output_scale
from private_bus import session_bus
from session import command_stream, desktop, root_image, session_owner, shared_root
from volumes import digest
from wayland_text import text_selection

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from media import check_commands


def running(app):
    streams = [s for s in app.streams() if s.fileno() >= 0]
    return app.service(select.select(streams, [], [], 0.05)[0])


def eyes(frames):
    size = os.fstat(frames.fileno()).st_size
    if size < SIZE:
        return b""
    start = (size // SIZE - 1) * SIZE + 16
    frame = os.pread(frames.fileno(), 128 * WIDTH * 4, start)
    return b"".join(frame[i:i + 160 * 4] for i in range(16 * WIDTH * 4, len(frame), WIDTH * 4))


def gaze(app, session, frames, previous=b""):
    deadline = time.monotonic() + 30
    motion = 0
    while time.monotonic() < deadline and running(app):
        pixels = eyes(frames)
        if pixels.count(b"\xff" * 4) < 4000:
            continue
        if not previous or sum(a != b for a, b in zip(pixels, previous)) > 300:
            return pixels
        if motion % 8 == 0:
            send_input(session.seat, ((3, 430 if motion % 16 == 0 else 44, 160),))
        motion += 1
    raise ValueError("X11 client did not draw or respond to pointer input")


@contextlib.contextmanager
def xclient(root, command, bash, cwd, errors, bus, session):
    with fork_connection(root.shell) as peer, command_stream(
            bash, root._replace(shell=peer), cwd, errors, bus=bus, compositor=session) as (stream, process):
        stream.settimeout(20)
        stream.sendall(b"export DISPLAY=:1 LANG=C; " + command + b"\n")
        stream.shutdown(socket.SHUT_WR)
        yield stream
        require(process.wait(timeout=20) == 0, "X11 helper failed")


def output(root, command, *args):
    with xclient(root, command, *args) as stream, stream.makefile("rb") as source:
        data = source.read(8193)
        require(len(data) <= 8192, "Unexpected X11 helper output")
        return data


def display_scale(root, viewer, session, *args):
    for scale in (2, 1):
        output_scale(session, str(scale).encode())
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline and running(viewer):
            data = output(root, b"exec /usr/bin/xwininfo -root", *args, session)
            match = re.search(rb"Width: (\d+)\s+Height: (\d+)", data)
            windows = session.request("Windows")["Windows"]
            if match and len(windows) == 1:
                logical = windows[0]["layout"]["window_size"]
                if tuple(map(int, match.groups())) == tuple(n * scale for n in logical):
                    break
        else:
            raise ValueError("The X11 root does not match the scaled Niri window")
    print("PASS the live X11 display follows the Linux window at 2x and 1x")


def clipboard(root, viewer, session, *args):
    selection = session.clipboard
    send_input(session.seat, ((3, 215, 190), (1, 272, 1), (1, 272, 0)))
    selection.offer(b"Wayland to X11")
    deadline = time.monotonic() + 20
    while output(root, b"exec /usr/bin/xsel -n -b -o", *args, session) != b"Wayland to X11":
        require(time.monotonic() < deadline and running(viewer), "X11 did not receive the Wayland text")
    with xclient(root, b"printf 'X11 to Wayland' | /usr/bin/xsel -n -b -i", *args, session):
        deadline = time.monotonic() + 20
        while selection.source is not None or selection.current is None:
            require(time.monotonic() < deadline and running(viewer), "X11 did not replace the selection")
        require(selection.read() == b"X11 to Wayland", "Wrong X11 clipboard contents")
        selection.offer(b"replacement")
    print("PASS X11 and Wayland exchanged text in both directions on the private display")


def exercise(cwd, image, frames, errors, compositor, bash, daemon):
    with shared_root(bash, image, cwd, errors, user="linxnu") as root, session_bus(
            daemon, cwd, errors, identity=session_owner(root, "linxnu")) as bus, desktop(
                compositor, cwd, None, frames, errors, root=root) as (session, niri):
        verified = check_commands(root)
        require(all(verified.get(name) for name in ("Xwayland", "xkbcomp", "xeyes", "xsetroot", "xwininfo", "xsel")),
                "Installed X11 commands did not match this build")
        reduced, _, _, displays = discovered_menu(root.shell, bash, verified | {"xkbcomp": False})
        require("xeyes" not in reduced and not displays, "X11 menu ignored an unverified helper")
        names, extra, terms, displays = discovered_menu(root.shell, bash, verified,
                                                        extra=(("xsetroot", False),), x11=("xsetroot",))
        require(displays == ("xsetroot", "xeyes") and terms.get("xeyes") == "eyes",
                "X11 launcher or its installed display dependencies were missed")
        entries = menu_commands(names, extra=extra, x11=displays)
        print("PASS found xeyes in the installed desktop menu and selected Xwayland from its libraries")
        stream = captures(frames, niri, latest=True)
        dismiss(session, stream, next(stream))
        args = bash, root.shell, cwd, errors, bus, session
        with text_selection(session) as session.clipboard, contextlib.ExitStack() as stack:
            viewer = XApplication(1, entries["xeyes"], *args)
            stack.enter_context(viewer.stack)
            initial = gaze(viewer, session, frames)
            gaze(viewer, session, frames, initial)
            display_scale(root, viewer, session, bash, cwd, errors, bus)
            clipboard(root, viewer, session, bash, cwd, errors, bus)
            windows = session.request("Windows")["Windows"]
            require(len(windows) == 1 and windows[0]["app_id"] == "org.freedesktop.Xwayland" and
                    windows[0]["is_focused"], "Missing Xwayland window")
            session.request({"Action": {"CloseWindow": {"id": windows[0]["id"]}}})
            require(viewer.process.wait(timeout=20) == 0, "Xwayland failed to close")
        session.clipboard = None
        setter = XApplication(1, entries["xsetroot"], *args)
        with setter.stack:
            deadline = time.monotonic() + 30
            while running(setter):
                require(time.monotonic() < deadline, "Xwayland retained the display after client exit")
            require(setter.client is not None and setter.client.process.poll() == 0 and setter.process.poll() == 0,
                    "X11 display reuse failed")
        require(niri.poll() is None, "Niri exited when Xwayland closed")


def run(path, *args):
    require(len(args) >= 3, "Expected Niri, Linux root and dbus-daemon")
    commands = [[*args[:-3], Path(binary).resolve()] for binary in args[-3:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        with root_image(path) as image:
            before = digest(path)
            try:
                exercise(cwd, image, frames, errors, *commands)
            except Exception:
                sys.stderr.buffer.write(os.pread(errors.fileno(), 16384, 0))
                raise
            locked(path)
        log = os.pread(errors.fileno(), 1 << 20, 0)
        require(log.count(b" unmounted, ") == 1 and b"Niri display server=0 frames=" in log, "Unclean X11 shutdown")
        require(not os.listdir(cwd) and before == digest(path), "Host directory or Linux image changed")
        print("PASS installed Xwayland, xkbcomp, xeyes pointer input, xsetroot, private display reuse and unmount")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
