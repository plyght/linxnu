import os
import socket
import struct
import sys
import tempfile
import time
from pathlib import Path

from desktop_commands import WIDTH, bash_prompt, captures, dismiss, locked, require, type_line
from private_bus import session_bus
from quickshell import LAYER
from session import command_stream, desktop, root_image, shared_root
from volumes import digest
from wayland import message, string


def disconnect_during_keymap(session):
    display, allocator = session.wayland()
    with display, allocator:
        display.settimeout(10)
        allocator.settimeout(10)
        display.sendall(message(1, 1, 2))
        data = bytearray()
        files = []
        try:
            for _ in range(256):
                while len(data) < 8 or len(data) < struct.unpack_from("<H", data, 6)[0]:
                    packet, rights, flags, _ = socket.recv_fds(display, 65536, 2)
                    files.extend(rights)
                    require(packet and not flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC), "Incomplete display event")
                    data.extend(packet)
                target, op, size = struct.unpack_from("<IHH", data)
                require(size >= 8 and not size % 4, "Malformed display event")
                payload = data[8:size]
                del data[:size]
                if target == 2 and op == 0 and payload[8:16] == b"wl_seat\0":
                    seat = struct.unpack_from("<I", payload)[0]
                    display.sendall(message(2, 0, seat, string("wl_seat"), 1, 3) + message(3, 1, 4))
                if target == 4 and op == 0:
                    require(len(files) == 1 and len(payload) == 8, "Missing keyboard descriptor")
                    allocator.shutdown(socket.SHUT_RD)
                    require(socket.send_fds(allocator, [b"K"], files) == 1, "Missing keymap request")
                    return
            raise ValueError("No keyboard keymap")
        finally:
            for fd in files:
                os.close(fd)


def discover(channel):
    channel.settimeout(40)
    try:
        with channel.makefile("rb") as stream:
            channel.sendall(b'echo "$WAYLAND_DISPLAY $XDG_SESSION_TYPE"; wayland-info; echo result=$?\n')
            require(stream.readline(128) == b"linxnu-wayland wayland\n", "Wrong Wayland display or session type")
            required = {b"wl_compositor", b"wl_shm", b"xdg_wm_base"}
            for _ in range(4096):
                line = stream.readline(4096)
                require(line.endswith(b"\n"), "Incomplete Wayland output")
                if line.startswith(b"result="):
                    require(line == b"result=0\n" and not required, "Missing Niri interfaces")
                    break
                if line.startswith(b"interface: '"):
                    required.discard(line.split(b"'")[1])
            else:
                raise ValueError("Unbounded Wayland output")
            for path in (b"/tmp/not-ours", b"/run/user/1100/linxnu-wayland"):
                channel.sendall(b"WAYLAND_DISPLAY=" + path + b" wayland-info >/tmp/foreign 2>&1; echo $?\n")
                require(int(stream.readline(128)) != 0, "Connected to an unrelated display")
    finally:
        channel.settimeout(None)


def focus(session, shell, panel, launched):
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        status, panel_status = shell.poll(), panel.poll()
        require(status is None and panel_status is None,
                f"Desktop exited after launch={launched} (command={status}, panel={panel_status})")
        windows = session.request("Windows")["Windows"]
        bash = [w for w in windows if w["title"] == "Bash" and w["is_focused"] != launched]
        app = [w for w in windows if w["title"] == "simple-shm" and w["is_focused"]]
        if len(windows) == 1 + launched and len(bash) == 1 and len(app) == launched:
            return (app or bash)[0]
        time.sleep(0.05)
    raise ValueError(f"Unexpected windows after launch={launched}: {windows!r}")


def exercise(cwd, image, frames, errors, compositor, panel, bash, daemon):
    with shared_root(bash, image, cwd, errors) as root, session_bus(daemon, cwd, errors) as bus, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri)
        blank = dismiss(session, stream, next(stream))
        disconnect_during_keymap(session)
        with command_stream(bash, root, cwd, errors, bus=bus, compositor=session) as (channel, shell), \
                session.connection() as ipc:
            discover(channel)
            channels = {"niri": ipc, "shell": channel}
            with session.application(panel, shell=True, channels=channels, bus=bus) as qs:
                ipc.close()
                channel.close()
                window = focus(session, shell, qs, False)
                bash_prompt(stream, shell, qs)
                type_line(session.seat, "set -e; weston-simple-shm")
                app = focus(session, shell, qs, True)
                require(app["workspace_id"] == window["workspace_id"] and
                        app["app_id"] == "org.freedesktop.weston.simple-shm", "Wrong desktop client")
                deadline = time.monotonic() + 45
                for frame in stream:
                    right = memoryview(frame)[64 * WIDTH * 4:].cast("I")
                    colors = set()
                    for start in range(WIDTH // 2, len(right), WIDTH):
                        colors.update(right[start:start + WIDTH // 2])
                    if len(colors) > 350 and frame.count(bytes.fromhex("241810ff")) > 180000:
                        break
                    require(time.monotonic() < deadline, "No client pixels alongside Bash")
                require(session.request("Layers") == {"Layers": [LAYER]}, "Panel vanished during launch")
                session.request({"Action": {"CloseWindow": {"id": app["id"]}}})
                require(focus(session, shell, qs, False)["id"] == window["id"], "Lost original shell")
                stream = captures(frames, niri, fresh=True)
                bash_prompt(stream, shell, qs, submitted=True, empty=blank[:4])
                type_line(session.seat, "test $? -eq 0 && exit 23; exit 24")
                status = shell.wait(timeout=40)
                require(status == 23, f"Wayland client or next Bash command failed ({status})")
                require(niri.poll() is None and qs.poll() is None, "Shell exit stopped desktop")


def run(path, *args):
    require(len(args) >= 4, "Expected Niri, Quickshell, Linux root and dbus-daemon")
    commands = [[*args[:-4], Path(program).resolve()] for program in args[-4:]]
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
        require(before == digest(path) and not os.listdir(cwd), "Session changed the Linux root or host")
        print("PASS installed Wayland discovery, keyboard launch, shared panel, client pixels and Bash focus")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
