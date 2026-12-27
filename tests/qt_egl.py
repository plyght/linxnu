import os
import re
import sys
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path

from desktop_commands import locked, output_rows, type_line
from desktop_session import CLIENT_CONFIG, LAYER, WIDTH, captures, check_clock, check_switch, desktop, dismiss, require
from egl_reports import check_buffers
from desktop_packages import AURORA
from notifications import TOAST, area, wait_for
from pond_calendar import check_calendar
from private_bus import session_bus
from session import command_stream, root_image, shared_root
from session_bus import call
from volumes import digest


def check_report(log, mode):
    renderer = b"ANGLE Metal Renderer" if mode == "metal" else b"softpipe"
    qt = re.findall(rb"qt.rhi.general: OpenGL VENDOR: .*? RENDERER: (.+?) VERSION: OpenGL ES 3\.", log)
    displays = re.findall(rb"Wayland GLES renderer (.+)", log)
    require(qt and len(displays) >= 3 and all(renderer in entry for entry in qt + displays),
            "Expected Qt Quick and Niri on the selected GLES renderer")
    require(b"Exiting due to IPC request" in log and b"GLES validation " not in log and
            b"Failed to copy" not in log, "Unclean Qt EGL exit")
    require(b"ClockSwitch.qml" not in log and b"Failed to load configuration" not in log,
            "Qt Quick Controls failed to load")
    check_buffers(log, mode, len(displays) - 1, "Qt")


def exercise(cwd, frames, errors, compositor, panel):
    with desktop(compositor, cwd, CLIENT_CONFIG, frames, errors) as (session, niri):
        stream = captures(frames, niri)
        next(stream)
        require(session.request("Layers") == {"Layers": []}, "Unexpected layer on startup")
        with session.connection() as ipc, session.application(panel, shell=True, channels={"niri": ipc}):
            check_clock((frame[:32 * WIDTH * 4] for frame in stream), WIDTH)
            require(session.request("Layers") == {"Layers": [LAYER]}, "Missing Qt EGL top layer")
            check_switch(session, stream)
            check_calendar(session, stream)
        require(session.request("Layers") == {"Layers": []}, "Qt EGL layer survived exit")


def overlays(bus, caller, cwd, errors, session, stream):
    def notify(handle, message):
        reply = call(bus, caller, cwd, errors, "Notifications", "Notify",
                     "Linxnu", f"uint32 {handle}", "", "Pond", message, "@as []", "@a{sv} {}", "0")
        match = re.fullmatch(rb"\(uint32 ([1-9][0-9]*),\)", reply)
        require(match and handle in ("0", match[1].decode()), "Missing or replaced notification ID")
        return match[1].decode()

    def replace(layers):
        notify(handle, "The calendar is open")
        for _ in range(24):
            region = area(next(stream))
            if len(set(memoryview(region).cast("I"))) <= 50:
                continue
            if sum(a != b for a, b in zip(previous, region)) < 500:
                continue
            require(session.request("Layers")["Layers"] == layers, "Replacement changed the active layers")
            print("PASS D-Bus notification redrew while the calendar stayed open", flush=True)
            return
        raise ValueError("Notification did not update under the calendar")

    require(b"'body'" in call(bus, caller, cwd, errors, "Notifications", "GetCapabilities"),
            "Missing notification server")
    handle = notify("0", "Hello from Arch Linux")
    original = wait_for(session, stream, True)
    notify(handle, "Pond and Bash are open")
    previous = wait_for(session, stream, True, original)
    check_calendar(session, stream, other=(TOAST,), on_open=replace)
    require(call(bus, caller, cwd, errors, "Notifications", "CloseNotification", f"uint32 {handle}") == b"()",
            "Could not close D-Bus notification")
    wait_for(session, stream, False)


def commands(cwd, frames, errors, path, image, compositor, panel, bash, daemon=None, caller=None):
    connection = session_bus(daemon, cwd, errors) if daemon else nullcontext()
    with shared_root(bash, image, cwd, errors) as root, connection as bus, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri)
        dismiss(session, stream, next(stream))
        terminal = command_stream(bash, root, cwd, errors, bus=bus, compositor=session if bus else None)
        with terminal as (client, shell), session.connection() as ipc:
            channels = {"niri": ipc, "shell": client}
            with session.application(panel, shell=True, channels=channels, bus=bus) as qs:
                client.close()
                ipc.close()
                deadline = time.monotonic() + 45
                while next(stream).count(bytes.fromhex("241810ff")) <= 240000:
                    require(time.monotonic() < deadline, "Bash window never appeared")
                window, = session.request("Windows")["Windows"]
                require(window["title"] == "Bash" and window["is_focused"], "Missing focused Bash window")
                require(session.request("Layers") == {"Layers": [LAYER]}, "Missing simultaneous Pond panel")
                locked(path)
                check_clock((frame[:32 * WIDTH * 4] for frame in stream), WIDTH)
                check_switch(session, stream)
                if bus:
                    overlays(bus, caller, cwd, errors, session, stream)
                    restored, = session.request("Windows")["Windows"]
                    require(restored["id"] == window["id"] and restored["is_focused"],
                            "Closing Pond overlays did not restore Bash focus")
                    cursor = bytes.fromhex("fff5f1ff")
                    for _ in range(18):
                        if next(stream)[680 * WIDTH * 4:].count(cursor) >= 8:
                            break
                    else:
                        raise ValueError("Bash input cursor did not return after closing the overlays")
                    print("PASS Pond calendar and notification rendered together over Bash and restored focus")
                for count, line in enumerate(("echo 42", "echo $((6*7))"), 1):
                    type_line(session.seat, line)
                    deadline = time.monotonic() + 42
                    while len(lines := output_rows(next(stream))) < count:
                        require(time.monotonic() < deadline and shell.poll() is None and qs.poll() is None,
                                "Missing Bash command output")
                    require(len(lines) == count, "Unexpected number of Bash responses")
                require(lines[0] == lines[1], "Rendered Bash arithmetic did not match")
                type_line(session.seat, "exit 0")
                require(shell.wait(timeout=35) == 0, "Bash did not exit cleanly")
                session.request({"Action": {"CloseWindow": {"id": window["id"]}}})
                deadline = time.monotonic() + 45
                while session.request("Windows")["Windows"]:
                    require(time.monotonic() < deadline, "Bash window did not close")
                    next(stream)
                check_clock((frame[:32 * WIDTH * 4] for frame in stream), WIDTH)
                require(session.request("Layers") == {"Layers": [LAYER]}, "Closing Bash also closed the panel")
                locked(path)
        require(session.request("Windows") == {"Windows": []} and session.request("Layers") == {"Layers": []},
                "Window or layer survived EGL Quickshell exit")


def run(mode, *args):
    root = args[:1] == ("--root",)
    bus = root and args[2:3] == ("--bus",)
    count, offset = (5, 3) if bus else (3, 2) if root else (2, 0)
    require(mode in ("linux", "metal") and len(args) >= count + offset,
            "Expected renderer, [--root image [--bus]], Niri, EGL Quickshell, [Bash [dbus-daemon gdbus]]")
    prefix = args[offset:-count]
    programs = [[*prefix, Path(binary).resolve()] for binary in args[-count:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            if root:
                path = Path(args[1])
                with root_image(path) as image:
                    before = digest(path)
                    commands(cwd, frames, errors, path, image, *programs)
                    require(digest(path) == before, "Linux root changed")
            else:
                exercise(cwd, frames, errors, *programs)
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:16384])
        require(not os.listdir(cwd), "An app wrote to its host working directory")
        if root:
            qt = b"Verified %d Quickshell files" % (216 if AURORA else 217)
            require(b"Verified 97 Niri files" in log and qt in log and
                    len(re.findall(rb"PASS (ext4|btrfs) unmounted, [1-9]\d* reads,", log)) == 1,
                    "Missing shared-root verification or clean unmount")
            print("PASS Pond panel and Bash shared one read-only root and rendered matching arithmetic")
        if bus:
            require(log.count(b"Wayland EGL shared buffers ") == 4, "Expected exactly four Qt EGL windows")
        check_report(log, mode)
        print("PASS hosted Pond panel rendered using OpenGL ES 3")


if __name__ == "__main__":
    run(*sys.argv[1:])
