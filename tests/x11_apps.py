import os
import select
import sys
import tempfile
import time
from pathlib import Path

from desktop_commands import WIDTH, captures, dismiss, locked, require, send_input
from desktop_session import SIZE
from applications import XApplication, available, menu_commands
from private_bus import session_bus
from session import desktop, root_image, session_owner, shared_root
from volumes import digest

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


def exercise(cwd, image, frames, errors, compositor, bash, daemon):
    with shared_root(bash, image, cwd, errors, user="linxnu") as root, session_bus(
            daemon, cwd, errors, identity=session_owner(root, "linxnu")) as bus, desktop(
                compositor, cwd, None, frames, errors, root=root) as (session, niri):
        verified = check_commands(root)
        require(all(verified.get(name) for name in ("Xwayland", "xkbcomp", "xeyes", "xsetroot")),
                "Installed X11 commands did not match this build")
        extra = (("xeyes", False), ("xsetroot", False))
        entries = menu_commands(available(bash, verified, extra=extra), extra=extra)
        stream = captures(frames, niri, latest=True)
        dismiss(session, stream, next(stream))
        args = bash, root.shell, cwd, errors, bus, session
        viewer = XApplication(1, entries["xeyes"], *args)
        with viewer.stack:
            initial = gaze(viewer, session, frames)
            gaze(viewer, session, frames, initial)
            windows = session.request("Windows")["Windows"]
            require(len(windows) == 1 and windows[0]["app_id"] == "org.freedesktop.Xwayland" and
                    windows[0]["is_focused"], "Missing Xwayland window")
            session.request({"Action": {"CloseWindow": {"id": windows[0]["id"]}}})
            require(viewer.process.wait(timeout=20) == 0, "Xwayland failed to close")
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
