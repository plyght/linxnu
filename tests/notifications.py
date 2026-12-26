import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

from desktop_session import WIDTH, captures, dismiss, send_input
from pond_workspace import indicator, switch_by_click
from private_bus import session_bus
from quickshell import LAYER
from session import command_stream, desktop, root_image, shared_root
from session_bus import call, require
from volumes import digest

TOAST = dict(LAYER, namespace="pond-notification-toast-winit", layer="Overlay")


def area(frame):
    return b"".join(frame[(y * WIDTH + WIDTH - 300) * 4:(y * WIDTH + WIDTH - 12) * 4]
                    for y in range(44, 152))


def wait_for(session, stream, visible, previous=None):
    until = time.monotonic() + 50
    for frame in stream:
        require(time.monotonic() < until, "Notification frame timed out")
        region = area(frame)
        if (len(set(memoryview(region).cast("I"))) > 50) != visible:
            continue
        if previous and sum(a != b for a, b in zip(previous, region)) < 500:
            continue
        layers = session.request("Layers")["Layers"]
        if len(layers) != (2 if visible else 1) or LAYER not in layers or (visible and TOAST not in layers):
            continue
        windows = session.request("Windows")["Windows"]
        require(len(windows) == 1 and windows[0]["title"] == "Bash" and windows[0]["is_focused"],
                "Notification changed keyboard focus")
        return region
    raise ValueError("Missing notification frame")


def check(bus, client, cwd, errors, session, stream, panel, channel):
    def query(method, *args):
        return call(bus, client, cwd, errors, "Notifications", method, *args)

    def notify(message, previous=0, ttl=0):
        output = query("Notify", "Linxnu", str(previous), "", "Pond", message, "[]", "{}", str(ttl))
        match = re.fullmatch(rb"\(uint32 ([1-9][0-9]*),\)", output)
        require(match, "Invalid notification ID")
        return int(match[1])

    name = "org.freedesktop.Notifications"
    require(b"'body'" in query("GetCapabilities"), "No notification body support")
    owner = call(bus, client, cwd, errors, "DBus", "GetConnectionUnixProcessID", name)
    require(owner == f"(uint32 {panel.pid},)".encode(), "Wrong notification server PID")
    channel.sendall(b"gdbus call --session --dest org.freedesktop.Notifications "
                    b"--object-path /org/freedesktop/Notifications --method org.freedesktop.Notifications.Notify "
                    b"Linxnu 0 '' Pond 'Sent from the Arch shell' '[]' '{}' 0\n")
    wait_for(session, stream, True)
    send_input(session.seat, ((3, WIDTH - 210, 89), (1, 272, 1), (1, 272, 0), (3, 240, 48)))
    wait_for(session, stream, False)
    first = notify("Hello from Arch Linux")
    pixels = wait_for(session, stream, True)
    require(notify("Replacement message with a longer body", first) == first, "Message replacement failed")
    changed = wait_for(session, stream, True, pixels)
    second = notify("A second message")
    require(second != first, "Reused live notification ID")
    latest = wait_for(session, stream, True, changed)
    send_input(session.seat, ((3, WIDTH - 210, 89), (1, 272, 1), (1, 272, 0), (3, 240, 48)))
    wait_for(session, stream, True, latest)
    require(query("CloseNotification", str(first)) == b"()", "Could not close notification")
    wait_for(session, stream, False)
    start = time.monotonic()
    notify("This message will expire", ttl=10000)
    for frame in stream:
        require(time.monotonic() - start < 45, "No frame for timed notification")
        if len(set(memoryview(area(frame)).cast("I"))) > 50:
            break
    wait_for(session, stream, False)
    require(time.monotonic() - start >= 9, "Timed notification disappeared early")
    require(panel.poll() is None, "Notification expiry stopped Pond")


def check_compositor(channel, session):
    channel.settimeout(30)
    with channel.makefile("rb") as stream:
        for request in ("workspaces", "version", "windows"):
            channel.sendall(f"niri msg -j {request} || echo failed\n".encode())
            data = stream.readline(65536)
            try:
                reply = json.loads(data)
            except json.JSONDecodeError as error:
                raise ValueError(f"Unexpected Niri {request} response {data[:512]!r}") from error
            field = request.title()
            current = session.request(field)[field]
            if request == "version":
                require(reply["cli"] == current and reply["compositor"] == current,
                        "Niri client and server versions disagree")
            else:
                require(reply == current, "Niri command reached the wrong session")
        channel.sendall(b"NIRI_SOCKET=/tmp/not-niri niri msg -j windows >/tmp/unexpected 2>&1; echo $?\n")
        require(int(stream.readline(128)) != 0, "Niri opened a foreign socket")
    channel.settimeout(None)


def switch_from_bash(channel, session, stream):
    for index in (2, 1):
        channel.sendall(f"niri msg action focus-workspace {index}\n".encode())
        deadline = time.monotonic() + 20
        while not any(ws["idx"] == index and ws["is_focused"] for ws in session.request("Workspaces")["Workspaces"]):
            require(time.monotonic() < deadline, f"Niri did not switch to workspace {index}")
            time.sleep(0.02)
        indicator(stream, index, occupied=index == 1)
        active, = [ws for ws in session.request("Workspaces")["Workspaces"] if ws["is_focused"]]
        require(active["idx"] == index, "Bash and the Pond workspace indicator disagree")
    print("PASS installed Niri CLI changed workspaces through Bash and Pond followed both switches", flush=True)


def exercise(cwd, image, frames, errors, compositor, panel, bash, daemon, client):
    with shared_root(bash, image, cwd, errors) as root, session_bus(daemon, cwd, errors) as bus, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri)
        dismiss(session, stream, next(stream))
        with command_stream(bash, root, cwd, errors, bus=bus, compositor=session) as (channel, shell), \
                session.connection() as ipc:
            check_compositor(channel, session)
            channels = {"niri": ipc, "shell": channel}
            with session.application(panel, shell=True, channels=channels, bus=bus) as qs:
                ipc.close()
                deadline = time.monotonic() + 50
                for frame in stream:
                    require(time.monotonic() < deadline, "Bash window did not appear")
                    if frame.count(bytes.fromhex("241810ff")) > 240000:
                        break
                check(bus, client, cwd, errors, session, stream, qs, channel)
                switch_from_bash(channel, session, stream)
                switch_by_click(session, stream, True)
                channel.close()
                require(shell.poll() is None and niri.poll() is None, "Desktop exited during notifications")
        require(b"org.freedesktop.Notifications" not in call(bus, client, cwd, errors, "DBus", "ListNames"),
                "Notification name survived panel exit")


def run(path, *args):
    require(len(args) >= 5, "Expected Niri, Quickshell, Linux root, dbus-daemon and gdbus")
    commands = [[*args[:-5], Path(program).resolve()] for program in args[-5:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        with root_image(path) as image:
            before = digest(path)
            try:
                exercise(cwd, image, frames, errors, *commands)
            except Exception:
                errors.seek(0)
                sys.stderr.buffer.write(errors.read(16384))
                raise
        errors.seek(0)
        log = errors.read(1 << 20)
        require(log.count(b" unmounted, ") == 1 and b"Exiting due to IPC request" in log, "Unclean shutdown")
        require(before == digest(path) and not os.listdir(cwd), "Linux session changed the test root or host")
        print("PASS Arch Bash to Pond D-Bus notifications, replacement, queue, dismissal, expiry and keyboard focus")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
