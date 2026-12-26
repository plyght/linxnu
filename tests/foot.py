import os
import sys
import tempfile
import time
from pathlib import Path

from desktop_commands import KEYS, WIDTH, captures, dismiss, locked, require, send_input, type_line
from launch import desktop_clients
from private_bus import session_bus
from quickshell import LAYER
from session import desktop, root_image, shared_root
from volumes import digest


def focused(session, panel, shell, app, count):
    deadline = time.monotonic() + 65
    while time.monotonic() < deadline:
        status, panel_status = shell.poll(), panel.poll()
        require(status is None and panel_status is None,
                f"Terminal session stopped waiting for {app} (command={status}, panel={panel_status})")
        windows = session.request("Windows")["Windows"]
        for window in windows:
            if window["app_id"] == app and window["is_focused"] and len(windows) == count:
                return window
        time.sleep(0.1)
    raise ValueError(f"No focused {app} window")


def editor(seat, stream):
    def screen(opened):
        deadline = time.monotonic() + 65
        for frame in stream:
            require(time.monotonic() < deadline, "Missing Mg screen transition")
            white = frame.count(bytes.fromhex("ffffffff"), 96 * WIDTH * 4)
            if frame.count(bytes.fromhex("242424ff")) > 240000 and (white > 3000 if opened else white < 1000):
                return

    type_line(seat, "mg -n /tmp/note")
    screen(True)
    type_line(seat, "aurora desktop")
    send_input(seat, [(1, 29, 1), *((1, KEYS[c], value) for c in "xsxc" for value in (1, 0)), (1, 29, 0)])
    screen(False)
    type_line(seat, 'test $? -eq 0 && test "$(cat /tmp/note)" = "aurora desktop" && echo $((6*7)) >/tmp/answer')


def exercise(cwd, image, frames, errors, compositor, panel, bash, daemon):
    with shared_root(bash, image, cwd, errors) as root, session_bus(daemon, cwd, errors) as bus, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri)
        dismiss(session, stream, next(stream))
        with desktop_clients(session, root, bus, cwd, errors, bash, panel, foot=True) as (qs, shell):
            terminal = focused(session, qs, shell, "foot", 1)
            deadline = time.monotonic() + 45
            for frame in stream:
                if frame.count(bytes.fromhex("242424ff")) > 240000 and frame[:4] == bytes.fromhex("372315ff"):
                    break
                require(time.monotonic() < deadline, "No terminal pixels below the panel")
            require(session.request("Layers") == {"Layers": [LAYER]}, "Desktop panel missing")
            print("PASS installed Foot window and Pond panel on the same root", flush=True)
            previous = session.seat.gettimeout()
            session.seat.settimeout(20)
            try:
                editor(session.seat, stream)
                type_line(session.seat, "niri msg -j version >/tmp/niri")
                type_line(session.seat, "gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus "
                          "--method org.freedesktop.DBus.GetId >/tmp/bus")
                type_line(session.seat, 'test "$(cat /tmp/answer)" = 42 && test -s /tmp/niri && test -s /tmp/bus && weston-simple-shm')
            finally:
                session.seat.settimeout(previous)
            app = focused(session, qs, shell, "org.freedesktop.weston.simple-shm", 2)
            require(app["workspace_id"] == terminal["workspace_id"], "Client opened on the wrong workspace")
            deadline = time.monotonic() + 45
            for frame in stream:
                pixels = memoryview(frame)[96 * WIDTH * 4:].cast("I")
                colors = set()
                for start in range(WIDTH // 2, len(pixels), WIDTH):
                    colors.update(pixels[start:start + WIDTH // 2])
                if frame.count(bytes.fromhex("242424ff")) > 200000 and len(colors) > 350:
                    break
                require(time.monotonic() < deadline, "Missing app beside the terminal")
            session.request({"Action": {"CloseWindow": {"id": app["id"]}}})
            require(focused(session, qs, shell, "foot", 1)["id"] == terminal["id"], "Original terminal lost")
            type_line(session.seat, "exit 0")
            require(shell.wait(timeout=40) == 0, "Foot did not exit cleanly")
            require(niri.poll() is None and qs.poll() is None, "Terminal exit stopped the desktop")
            print("PASS Foot saved text in Mg, checked files, Niri and D-Bus, opened a Wayland window, regained focus and exited")


def run(path, *args):
    require(len(args) >= 4, "Expected Niri, Quickshell, Linux root and dbus-daemon")
    commands = [[*args[:-4], Path(binary).resolve()] for binary in args[-4:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        with root_image(path) as image:
            before = digest(path)
            try:
                exercise(cwd, image, frames, errors, *commands)
            except Exception:
                errors.seek(0)
                sys.stderr.buffer.write(errors.read(16384))
                raise
            locked(path)
        errors.seek(0)
        log = errors.read(1 << 20)
        require(log.count(b" unmounted, ") == 1 and b"Exiting due to IPC request" in log, "Unclean shutdown")
        require(not os.listdir(cwd) and before == digest(path), "Host directory or Linux image changed")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
