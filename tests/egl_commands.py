import os
import re
import sys
import tempfile
import time
from pathlib import Path

from desktop_commands import bash_prompt, locked, type_line
from desktop_session import LAYER, captures, dismiss, require, triangle
from egl_reports import check_buffers
from foot import focused
from launch import desktop_clients
from private_bus import session_bus
from session import desktop, root_image, shared_root
from volumes import digest


def exercise(cwd, image, frames, errors, compositor, panel, bash, daemon, *, foot):
    with shared_root(bash, image, cwd, errors) as root, session_bus(daemon, cwd, errors) as bus, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri)
        dismiss(session, stream, next(stream))
        with desktop_clients(session, root, bus, cwd, errors, bash, panel, foot=foot) as (qs, shell):
            original = focused(session, qs, shell, "foot" if foot else "org.quickshell", 1)
            background = bytes.fromhex("242424ff" if foot else "241810ff")
            if foot:
                deadline = time.monotonic() + 45
                while next(stream).count(background) < 240000:
                    require(time.monotonic() < deadline, "Foot did not draw")
            else:
                bash_prompt(stream, shell, qs)
            type_line(session.seat, "exec weston-simple-egl" if foot else "weston-simple-egl")
            app = focused(session, qs, shell, "org.freedesktop.weston.simple-egl", 2)
            require(app["title"] == "simple-egl" and app["workspace_id"] == original["workspace_id"],
                    "Unexpected OpenGL ES client")
            widths = set()
            for _ in range(48):
                frame = next(stream)
                width = triangle(frame)
                if width is not None and frame.count(background) >= 180000:
                    widths.add(width)
                if len(widths) >= 2:
                    break
            require(len(widths) >= 2, "Missing animated OpenGL ES triangle beside Bash")
            require(session.request("Layers") == {"Layers": [LAYER]}, "Pond disappeared during launch")
            session.request({"Action": {"CloseWindow": {"id": app["id"]}}})
            if not foot:
                restored = focused(session, qs, shell, "org.quickshell", 1)
                require(original["id"] == restored["id"], "Bash window changed")
                bash_prompt(stream, shell, qs, submitted=True)
                type_line(session.seat, "test $? -eq 0 && exit 23; exit 24")
            status = shell.wait(timeout=45)
            require(status == (0 if foot else 23), f"Unexpected exit after OpenGL ES client ({status})")
            require(niri.poll() is None and qs.poll() is None, "Shell exit stopped desktop")


def run(path, *args):
    foot = args[:1] == ("--foot-exec",)
    if foot:
        args = args[1:]
    require(len(args) >= 4, "Expected Niri, Quickshell, Linux root and dbus-daemon")
    commands = [[*args[:-4], Path(program).resolve()] for program in args[-4:]]
    os.environ.update(LINXNU_APP_TRANSFER="verify", LINXNU_METAL_UPLOAD="verify")
    mode = "metal" if sys.platform == "darwin" else "linux"
    renderer = b"ANGLE Metal Renderer" if mode == "metal" else b"softpipe"
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            with root_image(path) as image:
                before = digest(path)
                exercise(cwd, image, frames, errors, *commands, foot=foot)
                locked(path)
            log = os.pread(errors.fileno(), 1 << 20, 0)
            require(log.count(b" unmounted, ") == 1 and b"Exiting due to IPC request" in log, "Unclean shutdown")
            displays = re.findall(rb"Wayland GLES renderer (.+)", log)
            require(len(displays) == 2 and all(renderer in name for name in displays), "Unexpected GLES renderer")
            check_buffers(log, mode, 1, "App")
            require(before == digest(path) and not os.listdir(cwd), "Session changed the Linux root or host")
        except Exception:
            sys.stderr.buffer.write(os.pread(errors.fileno(), 32768, 0))
            raise
    if foot:
        print("PASS Foot kept the PTY across Bash exec, displayed OpenGL ES beside Pond and exited cleanly")
    else:
        print("PASS installed OpenGL ES window from Bash, animated pixels beside Pond and original shell restored")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
