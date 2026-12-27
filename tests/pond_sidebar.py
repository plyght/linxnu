import os
import sys
import tempfile
import time
from pathlib import Path

from app_menu import MENU, click
from applications import available
from desktop_commands import KEYS, WIDTH, captures, dismiss, locked, require, send_input, type_line
from desktop_session import LAYER
from foot import focused
from launch import desktop_clients
from private_bus import session_bus
from session import desktop, root_image, session_owner, shared_root
from volumes import digest

BASE = [dict(LAYER, namespace="pond-wallpaper", layer="Background"), dict(LAYER, namespace="pond-sidebar")]
CALENDAR = dict(MENU, namespace="pond-calendar-winit")


def region(frame, left, top, width, height):
    return b"".join(frame[4 * (y * WIDTH + left):4 * (y * WIDTH + left + width)] for y in range(top, top + height))


def wait_for(session, frames, layers, visible, failure):
    deadline = time.monotonic() + 85
    for frame in frames:
        if visible(frame) and session.request("Layers") == {"Layers": layers}:
            return frame
        require(time.monotonic() < deadline, failure)


def ready(frame):
    clock = region(frame, 18, 15, 90, 44)
    date = region(frame, 115, 15, 40, 44)
    map_row = region(frame, 18, 82, 135, 42)
    sky = region(frame, 10, 410, 146, 350)
    return (max(clock[::4]) >= 220 and max(date[::4]) >= 200 and max(map_row[::4]) >= 170 and
            len(set(memoryview(sky).cast("I"))) > 32 and frame.count(bytes.fromhex("241810ff")) > 240000)


def menu_ready(frame):
    row = region(frame, 390, 88, 1, 1)
    label = region(frame, 188, 78, 176, 22)
    return (any(all(abs(value - shade) <= 2 for value in row[:3]) for shade in (29, 42)) and
            len(set(memoryview(label).cast("I"))) >= 15)


def prompt(frame):
    field = region(frame, 190, 714, 380, 34)
    return field if field.count(bytes.fromhex("fff5f1ff")) >= 8 else None


def exercise(cwd, image, frames, errors, compositor, panel, bash, daemon):
    names = available(bash)
    require("weston-simple-shm" in names, "Missing the Wayland application")
    with shared_root(bash, image, cwd, errors, user="linxnu") as root, session_bus(
            daemon, cwd, errors, identity=session_owner(root, "linxnu")) as bus, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri, latest=True)
        dismiss(session, stream, next(stream))
        with desktop_clients(session, root, bus, cwd, errors, bash, [*panel, "--pond-sidebar"],
                             applications=names) as (qs, shell):
            original = focused(session, qs, shell, "org.quickshell", 1)
            initial = wait_for(session, stream, BASE, lambda f: ready(f) and prompt(f),
                               "Pond clock, date, workspace, sky or command prompt missing")
            empty = prompt(initial)
            print("PASS Pond daylight wallpaper, clock and live workspace map alongside Bash", flush=True)
            click(session, 80, 36)
            today = bytes.fromhex("f7a6cbff")
            wait_for(session, stream, [*BASE, CALENDAR], lambda f: region(f, 176, 86, 264, 226).count(today) >= 300,
                     "Calendar failed to open beside the clock")
            send_input(session.seat, ((1, 1, 1), (1, 1, 0)))
            wait_for(session, stream, BASE, lambda f: today not in region(f, 176, 86, 264, 226),
                     "Escape left the calendar open")
            print("PASS Pond calendar opened beside the sidebar and released the keyboard", flush=True)
            click(session, 85, 260)
            send_input(session.seat, ((1, KEYS["z"], 1), (1, KEYS["z"], 0)))
            wait_for(session, stream, [*BASE, MENU], menu_ready, "Pond app search failed to open beside the sidebar")
            send_input(session.seat, ((1, 14, 1), (1, 14, 0)))
            type_line(session.seat, "shm way")
            app = focused(session, qs, shell, "org.freedesktop.weston.simple-shm", 2)
            require(app["workspace_id"] == original["workspace_id"], "Sidebar launched on another workspace")
            session.request({"Action": {"CloseWindow": {"id": app["id"]}}})
            restored = focused(session, qs, shell, "org.quickshell", 1)
            require(restored["id"] == original["id"], "Closing the application lost the terminal")
            wait_for(session, captures(frames, niri, fresh=True, latest=True), BASE, lambda f: prompt(f) == empty,
                     "Search input reached Bash or its empty prompt did not regain focus")
            type_line(session.seat, 'test "$USER" = linxnu || exit 44; test "$PWD" = /home/linxnu || exit 45; exit 43',
                      interval=0.05)
            status = shell.wait(timeout=40)
            require(status == 43, f"Bash failed its account (44) or working directory (45) check ({status})")
            print("PASS Pond kept search input out of Bash, launched a Wayland client and restored the shell", flush=True)


def run(path, *args):
    require(len(args) >= 4, "Expected Niri, Quickshell, Linux root and dbus-daemon")
    commands = [[*args[:-4], Path(binary).resolve()] for binary in args[-4:]]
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
        require(log.count(b" unmounted, ") == 1 and b"Exiting due to IPC request" in log, "Unclean sidebar shutdown")
        require(b"WARN scene" not in log and b"GLES validation " not in log, "Pond sidebar rendering error")
        require(not os.listdir(cwd) and before == digest(path), "Host directory or Linux root changed")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
