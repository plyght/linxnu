import os
import re
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

from app_menu import MENU, click
from applications import available
from desktop_commands import KEYS, WIDTH, captures, dismiss, locked, require, send_input, type_line
from desktop_session import LAYER
from foot import focused
from launch import desktop_clients
from notifications import TOAST
from private_bus import session_bus
from session import desktop, root_image, session_owner, shared_root
from session_bus import call
from volumes import digest
from winit import HEIGHT

BASE = [dict(LAYER, namespace="pond-wallpaper", layer="Background"), dict(LAYER, namespace="pond-sidebar")]
CALENDAR = dict(MENU, namespace="pond-calendar-winit")
APPEARANCE = dict(MENU, namespace="pond-appearance")


def switch_windows(session, stream, qs, shell, original, app):
    overlay = dict(MENU, namespace="linxnu-windows-winit")
    center = WIDTH // 2

    def menu(second):
        def visible(frame):
            first = region(frame, center - 110, 76, 188, 24)
            other = region(frame, center - 110, 118, 188, 24)
            accent = bytes.fromhex("f7a6cbff")
            return (max(first.count(accent), other.count(accent)) >= 3500 and
                    len(set(memoryview(first).cast("I"))) > 15 and
                    (len(set(memoryview(other).cast("I"))) > 15) == second)

        wait_for(session, stream, [*BASE, overlay], visible, "Pond window list did not match its workspace filter")

    workspace, = [ws for ws in session.request("Workspaces")["Workspaces"] if ws["idx"] == 2]
    session.request({"Action": {"MoveWindowToWorkspace": {
        "window_id": app["id"], "reference": {"Id": workspace["id"]}, "focus": False}}})
    require(focused(session, qs, shell, original["app_id"], 2)["id"] == original["id"],
            "Moving Weston to another workspace lost Bash")
    wait_for(session, stream, BASE, ready, "Pond lost the sidebar after moving Weston")
    click(session, 85, 346)
    menu(True)
    click(session, center + 80, 38)
    menu(False)
    click(session, center - 80, 38)
    menu(True)
    click(session, center, 130)
    chosen = focused(session, qs, shell, app["app_id"], 2)
    require(chosen["id"] == app["id"] and chosen["workspace_id"] == workspace["id"],
            "Pond did not focus the existing Weston window on workspace 2")
    wait_for(session, stream, BASE, lambda f: not ready(f), "Window picker kept the keyboard after selecting Weston")
    click(session, 85, 346)
    menu(True)
    click(session, center, 88)
    restored = focused(session, qs, shell, original["app_id"], 2)
    require(restored["id"] == original["id"] and restored["workspace_id"] == original["workspace_id"],
            "Pond did not return to the original Bash window")
    wait_for(session, stream, BASE, ready, "Window picker stayed open after returning to Bash")
    print("PASS Pond filtered windows and switched between the same two windows across workspaces", flush=True)


def region(frame, left, top, width, height):
    return b"".join(frame[4 * (y * WIDTH + left):4 * (y * WIDTH + left + width)] for y in range(top, top + height))


def wait_for(session, frames, layers, visible, failure):
    deadline = time.monotonic() + 85
    for frame in frames:
        if visible(frame) and session.request("Layers") == {"Layers": layers}:
            return frame
        require(time.monotonic() < deadline, failure)
    raise ValueError(failure)


def ready(frame):
    clock = region(frame, 18, 15, 90, 44)
    date = region(frame, 115, 15, 40, 44)
    map_row = region(frame, 18, 82, 135, 42)
    sky = region(frame, 10, 410, 146, 350)
    return (max(clock[::4]) >= 220 and max(date[::4]) >= 200 and max(map_row[::4]) >= 170 and
            len(set(memoryview(sky).cast("I"))) > 32 and frame.count(bytes.fromhex("241810ff")) > 240000)


def bash_geometry(frame):
    row = region(frame, 0, 520, WIDTH, 1)
    fill = bytes.fromhex("241810ff")
    return row.find(fill * 64) // 4, row.count(fill)


def toggle_sidebar(session, stream, original):
    height = original["layout"]["window_size"][1]
    gap = (HEIGHT - height) // 2
    expanded = 166
    compact = 58
    width = (WIDTH - expanded - 3 * gap) // 2
    growth = (expanded - compact) // 2
    observed = None

    def check_focus(expected):
        window, = session.request("Windows")["Windows"]
        require(window["id"] == original["id"] and window["is_focused"] and
                window["workspace_id"] == original["workspace_id"], "Toggling Pond lost the active Bash window")
        size = window["layout"]["window_size"]
        require(size == [expected, height], f"Expected Bash to measure {expected}x{height}, got {size}")

    def full(frame):
        left, size = bash_geometry(frame)
        return (size == width and (left == expanded + gap or abs(2 * left + size - WIDTH - expanded) <= 1)
                and ready(frame) and prompt(frame) is not None)

    initial = wait_for(session, stream, BASE, full, "Pond clock, date, workspace, sky or Bash layout missing")
    check_focus(width)
    edge, _ = bash_geometry(initial)
    print("PASS Pond daylight wallpaper, clock and live workspace map alongside Bash", flush=True)

    def collapsed(frame):
        nonlocal observed
        left, size = bash_geometry(frame)
        clock = max(region(frame, 15, 94, 38, 20)[::4])
        date = region(frame, 115, 15, 40, 44)[::4]
        observed = left, size, clock, max(date) - min(date)
        if size != width + growth or clock < 200 or max(date) - min(date) >= 64:
            return False
        if edge == expanded + gap:
            return left in (edge, compact + gap)
        return abs(2 * left + size - WIDTH - compact) <= 1

    toggle = ((1, 56, 1), (1, KEYS["b"], 1), (1, KEYS["b"], 0), (1, 56, 0))
    send_input(session.seat, toggle)
    try:
        wait_for(session, stream, BASE, collapsed, "Pond did not show the compact clock and return space to Bash")
    except ValueError as error:
        raise ValueError(f"{error}, started at x={edge} width={width}, "
                         f"last (x, width, clock, date contrast)={observed}") from error
    check_focus(width + growth)
    send_input(session.seat, toggle)
    wait_for(session, stream, BASE, lambda f: full(f) and bash_geometry(f)[0] == edge,
             "Pond did not restore the expanded sidebar and Bash prompt")
    check_focus(width)
    print("PASS Pond Alt+B returned 108 pixels to Niri and restored the same Bash workspace", flush=True)
    return prompt(initial)


def choose_north(session, stream):
    click(session, 80, 440)
    wait_for(session, stream, [*BASE, APPEARANCE],
             lambda f: region(f, 390, 364, 50, 50).count(bytes.fromhex("ddf2ffff")) > 100,
             "Pond did not show the selected Daylight symbol")
    click(session, 512, 292)
    wait_for(session, stream, BASE, lambda f: region(f, 25, 432, 16, 16).count(bytes.fromhex("e8c7b4ff")) > 80,
             "The sidebar did not switch to North")


def menu_ready(frame):
    row = region(frame, 390, 88, 1, 1)
    label = region(frame, 188, 78, 176, 22)
    return (any(all(abs(value - shade) <= 2 for value in row[:3]) for shade in (29, 42)) and
            len(set(memoryview(label).cast("I"))) >= 15)


def prompt(frame):
    field = memoryview(region(frame, 190, 714, 380, 34)).cast("I")
    columns = Counter(i % 380 for i, pixel in enumerate(field)
                      if pixel >> 24 == 255 and (pixel & 255) >= 254 and
                      244 <= (pixel >> 8 & 255) <= 246 and 240 <= (pixel >> 16 & 255) <= 242)
    return max((x for x, count in columns.items() if count >= 8), default=None)


def notification_center(bus, caller, cwd, errors, session, stream):
    def notify(text, previous=0):
        reply = call(bus, caller, cwd, errors, "Notifications", "Notify", "Desktop", f"uint32 {previous}",
                     "", "Linxnu", text, "@as []", "@a{sv} {}", "0")
        match = re.fullmatch(rb"\(uint32 ([1-9][0-9]*),\)", reply)
        require(match and (not previous or int(match[1]) == previous), "Unexpected notification ID")
        return int(match[1])

    def text(frame, x, y, width, height):
        pixels = region(frame, x, y, width, height)
        return sum(min(b, g, r) >= 200 for b, g, r in zip(pixels[::4], pixels[1::4], pixels[2::4]))

    def rows(frame):
        return (text(frame, 190, 302, 164, 36) > 110 and text(frame, 190, 386, 112, 33) > 65
                and text(frame, 190, 462, 124, 33) > 65)

    def toast(frame):
        return text(frame, 740, 78, 240, 40) > 60 and text(frame, 16, 380, 142, 32) > 80

    center = [*BASE, dict(MENU, namespace="pond-notification-center-winit")]
    handle = notify("First message")
    require(handle != notify("Second message"), "Missing second notification")
    wait_for(session, stream, [*BASE, TOAST], toast, "No active notification beside the sidebar")
    click(session, 85, 395)
    wait_for(session, stream, center, rows, "Missing notification list or second message")
    notify("First message has been updated", handle)
    wait_for(session, stream, center, lambda f: rows(f) and text(f, 310, 386, 123, 33) > 45,
             "No in-place replacement in the notification center")
    send_input(session.seat, ((1, 1, 1), (1, 1, 0)))
    wait_for(session, stream, [*BASE, TOAST], toast, "Escape did not restore the active notification")
    click(session, 85, 395)
    wait_for(session, stream, center, rows, "Could not reopen the active notifications")
    click(session, 410, 320)
    wait_for(session, stream, BASE, lambda f: prompt(f) is not None and not rows(f),
             "Clearing notifications did not return to Bash")
    print("PASS Pond listed two active notifications, replaced one and cleared both", flush=True)


def shortcuts(session, stream, panel, shell, original):
    def chord(*keys):
        send_input(session.seat, [(1, k, 1) for k in keys] + [(1, k, 0) for k in reversed(keys)])

    def close(window):
        session.request({"Action": {"CloseWindow": {"id": window["id"]}}})
        current = focused(session, panel, shell, "org.quickshell", 1)
        require(current["id"] == original["id"], "Pond shortcut lost the Bash window")

    chord(56, 28)
    terminal = focused(session, panel, shell, "foot", 2)
    require(terminal["workspace_id"] == original["workspace_id"], "Foot started on the wrong workspace")
    close(terminal)
    chord(29, 42, 57)
    wait_for(session, stream, [*BASE, MENU], menu_ready, "Shortcut did not open app search")
    chord(56, KEYS["b"])
    chord(1)
    wait_for(session, stream, BASE, ready, "Escape did not release the Apps keyboard grab")
    print("PASS Pond shortcuts opened Foot and Apps and restored Bash", flush=True)


def exercise(cwd, image, frames, errors, compositor, panel, bash, daemon, caller):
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
            empty = toggle_sidebar(session, stream, original)
            click(session, 80, 36)
            today = bytes.fromhex("f7a6cbff")
            wait_for(session, stream, [*BASE, CALENDAR], lambda f: region(f, 176, 86, 264, 226).count(today) >= 300,
                     "Calendar failed to open beside the clock")
            send_input(session.seat, ((1, 1, 1), (1, 1, 0)))
            wait_for(session, stream, BASE, lambda f: today not in region(f, 176, 86, 264, 226),
                     "Escape left the calendar open")
            print("PASS Pond calendar opened beside the sidebar and released the keyboard", flush=True)
            notification_center(bus, caller, cwd, errors, session, stream)
            click(session, 85, 260)
            send_input(session.seat, ((1, KEYS["z"], 1), (1, KEYS["z"], 0)))
            wait_for(session, stream, [*BASE, MENU], menu_ready, "Pond app search failed to open beside the sidebar")
            send_input(session.seat, ((1, 14, 1), (1, 14, 0)))
            type_line(session.seat, "shm way")
            app = focused(session, qs, shell, "org.freedesktop.weston.simple-shm", 2)
            require(app["workspace_id"] == original["workspace_id"], "Sidebar launched on another workspace")
            switch_windows(session, stream, qs, shell, original, app)
            session.request({"Action": {"CloseWindow": {"id": app["id"]}}})
            restored = focused(session, qs, shell, "org.quickshell", 1)
            require(restored["id"] == original["id"], "Closing the application lost the terminal")
            returned = wait_for(session, captures(frames, niri, fresh=True, latest=True), BASE,
                                lambda f: ready(f) and prompt(f) is not None, "Bash input cursor did not return")
            column = prompt(returned)
            require(abs(column - empty) <= 1, f"Search moved the Bash cursor from column {empty} to {column}")
            shortcuts(session, stream, qs, shell, original)
            choose_north(session, stream)
            print("PASS Pond previewed North on the read-only Linux home and dismissed the picker", flush=True)
            type_line(session.seat, 'test "$USER" = linxnu || exit 44; test "$PWD" = /home/linxnu || exit 45; exit 43',
                      interval=0.05)
            status = shell.wait(timeout=40)
            require(status == 43, f"Stray input, wrong Linux account (44) or working directory (45), got {status}")
            print("PASS Pond kept search input out of Bash, launched a Wayland client and restored the shell", flush=True)


def run(path, *args):
    require(len(args) >= 5, "Expected Niri, Quickshell, Linux root, dbus-daemon and gdbus")
    commands = [[*args[:-5], Path(binary).resolve()] for binary in args[-5:]]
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
