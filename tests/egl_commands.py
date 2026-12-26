import contextlib
import os
import re
import signal
import sys
import tempfile
import time
from pathlib import Path

from desktop_commands import bash_prompt, locked, type_line
from desktop_session import HEIGHT, LAYER, WIDTH, captures, dismiss, require, send_input, triangle
from egl_reports import check_buffers
from foot import focused
from keymap import await_panel
from launch import desktop_clients
from private_bus import session_bus
from pty_bridge import terminal_socket
from session import command_stream, desktop, root_image, shared_root
from volumes import digest


def pointer(frame, x, y):
    pixels = memoryview(frame).cast("I")
    region = [pixels[(y + row) * WIDTH + x + col] for row in range(-1, 23) for col in range(-1, 23)]
    return region.count(0xff112137) >= 100 and region.count(0xfffaffff) >= 50


class Transcript:
    def __init__(self):
        self.data = bytearray()

    def update(self, data):
        self.data.extend(data[:4096 - len(self.data)])
        return data


@contextlib.contextmanager
def clients(session, root, bus, cwd, errors, bash, panel, foot):
    if foot:
        with desktop_clients(session, root, bus, cwd, errors, bash, panel, foot=True) as pair:
            yield pair
        return
    trace = Transcript()
    with command_stream(bash, root, cwd, errors, bus=bus, compositor=session) as (channel, shell):
        channel.sendall(b"set -x\n")
        try:
            with terminal_socket(channel, screen=trace) as client, session.connection() as ipc, session.application(
                    panel, shell=True, channels={"niri": ipc, "shell": client}, bus=bus) as qs:
                client.close()
                ipc.close()
                yield qs, shell
            require(b"+ weston-simple-egl\n" in trace.data and b"+ test 0 -eq 0\n" in trace.data and
                    b"+ exit 23\n" in trace.data, "Missing Bash trace for the graphics client")
            require(b"simple-egl exiting" in trace.data and b"unable to load default left pointer" not in trace.data,
                    "OpenGL ES client did not load the cursor or exit normally")
        except Exception:
            print(f"Graphics test Bash trace {bytes(trace.data)!r}", file=sys.stderr)
            raise


@contextlib.contextmanager
def stopped(panel):
    panel.send_signal(signal.SIGSTOP)
    try:
        state = os.waitid(os.P_PID, panel.pid, os.WSTOPPED | os.WEXITED | os.WNOWAIT)
        require(state.si_code == os.CLD_STOPPED and state.si_status == signal.SIGSTOP, "Qt did not stop")
        yield
    finally:
        panel.send_signal(signal.SIGCONT)


def queued_shortcut(session, panel, shell, original):
    active, = [ws for ws in session.request("Workspaces")["Workspaces"] if ws["is_focused"]]
    require(active["idx"] == 1 and active["id"] == original["workspace_id"], "Unexpected initial workspace")
    send_input(session.seat, ((1, 29, 1), (1, 87, 1), (1, 87, 0), (1, 29, 0)))
    deadline = time.monotonic() + 30
    while not any(ws["idx"] == 2 and ws["is_focused"] for ws in session.request("Workspaces")["Workspaces"]):
        require(time.monotonic() < deadline and panel.poll() is None and shell.poll() is None,
                "Niri did not process the shortcut after the queued command")
        time.sleep(0.02)
    session.request({"Action": {"FocusWorkspace": {"reference": {"Index": 1}}}})
    require(focused(session, panel, shell, "org.quickshell", 1)["id"] == original["id"],
            "Lost the original Bash window")


def exercise(cwd, image, frames, errors, compositor, panel, bash, daemon, *, foot, queued=False):
    require(not queued or (sys.platform == "linux" and not foot), "Expected the Linux Qt focus test")
    with shared_root(bash, image, cwd, errors) as root, session_bus(daemon, cwd, errors) as bus, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri)
        blank = dismiss(session, stream, next(stream))
        require(pointer(blank, WIDTH // 2, HEIGHT // 2), "Niri did not render the session cursor")
        with clients(session, root, bus, cwd, errors, bash, panel, foot) as (qs, shell):
            original = focused(session, qs, shell, "foot" if foot else "org.quickshell", 1)
            await_panel(session, qs, [LAYER])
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
            x, y = WIDTH - 80, HEIGHT - 80
            stream = captures(frames, niri, fresh=True, latest=True)
            send_input(session.seat, ((3, x, y),))
            widths = set()
            triangles = backgrounds = pointers = 0
            deadline = time.monotonic() + 45
            for _ in range(120):
                frame = next(stream)
                width = triangle(frame)
                beside = frame.count(background) >= 180000
                cursor = pointer(frame, x, y)
                triangles += width is not None
                backgrounds += beside
                pointers += cursor
                if width is not None and beside and cursor:
                    widths.add(width)
                if len(widths) >= 2 or time.monotonic() >= deadline:
                    break
            require(len(widths) >= 2, f"Expected an animated OpenGL ES triangle beside Bash, "
                    f"triangles={triangles}, backgrounds={backgrounds}, pointers={pointers}, widths={sorted(widths)}")
            require(session.request("Layers") == {"Layers": [LAYER]}, "Pond disappeared during launch")
            with stopped(qs) if queued else contextlib.nullcontext():
                session.request({"Action": {"CloseWindow": {"id": app["id"]}}})
                if not foot:
                    restored = focused(session, qs, shell, "org.quickshell", 1)
                    require(original["id"] == restored["id"], "Bash window changed")
                    if not queued:
                        stream = captures(frames, niri, fresh=True)
                        bash_prompt(stream, shell, qs, submitted=True, empty=blank[:4])
                    type_line(session.seat, "test $? -eq 0 && exit 23; exit 24")
                    if queued:
                        queued_shortcut(session, qs, shell, original)
            status = shell.wait(timeout=45)
            require(status == (0 if foot else 23), f"Unexpected exit after OpenGL ES client ({status})")
            require(niri.poll() is None and qs.poll() is None, "Shell exit stopped desktop")
            if queued:
                print("PASS Bash received the command queued while Qt was stopped across focus changes")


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
            require(b"no default icon" not in log, "Missing Niri pointer theme")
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
