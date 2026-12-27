import os
import sys
import tempfile
import time
from pathlib import Path

from desktop_commands import locked, type_line
from desktop_session import HEIGHT, WIDTH, captures, dismiss, require
from foot import focused
from launch import desktop_clients, output_scale
from private_bus import session_bus
from session import desktop, root_image, shared_root
from volumes import digest
from window import observer


def rendered(stream, scale, lines):
    bar = bytes.fromhex("372315ff")
    background = bytes.fromhex("241810ff")
    ink = bytes.fromhex("ffe7dcff")
    cursor = bytes.fromhex("fff5f1ff")
    row = WIDTH * 4
    deadline = time.monotonic() + 40
    for frame in stream:
        require(time.monotonic() < deadline, f"Missing Bash frame at {scale}x after {lines} commands")
        if frame[7 * row:8 * row].count(bar) < WIDTH // 2 or frame.count(background) < 180000:
            continue
        if (frame[55 * row:56 * row].count(bar) > WIDTH // 2) != (scale == 2):
            continue
        if frame[(HEIGHT - 90) * row:].count(cursor) < 8:
            continue
        if frame[86 * scale * row:(HEIGHT - 60 * scale) * row].count(ink) >= lines:
            return


def exercise(cwd, image, frames, errors, compositor, panel, bash, daemon):
    with shared_root(bash, image, cwd, errors) as root, session_bus(daemon, cwd, errors) as bus, desktop(
            [*compositor, "--refresh-hz", "120"], cwd, None, frames, errors, root=root) as (session, niri), \
            observer(session) as read_mode:
        stream = captures(frames, niri)
        output_scale(session, b"2")
        dismiss(session, stream, next(stream))
        with desktop_clients(session, root, bus, cwd, errors, bash, panel) as (qs, shell):
            original = focused(session, qs, shell, "org.quickshell", 1)
            advertised = None
            for i, (scale, line) in enumerate(((2, "n=20; echo 42"), (1, "n=$((n+3)); echo 43"), (2, "exit $n"))):
                output = output_scale(session, str(scale).encode())
                info = output["logical"]
                require(info["scale"] == scale and info["width"] * scale == WIDTH and
                        info["height"] * scale == HEIGHT, "Wrong logical desktop size")
                rendered(stream, scale, i)
                mode = output["modes"][output["current_mode"]]
                advertised = read_mode(i + 5, expected_scale=scale) or advertised
                require(advertised == (mode["width"], mode["height"], mode["refresh_rate"]) == (WIDTH, HEIGHT, 120000),
                        f"Unexpected Niri or Wayland mode at {scale}x: {mode}, {advertised}")
                current = focused(session, qs, shell, "org.quickshell", 1)
                require(current["id"] == original["id"], "Backing scale changed the active window")
                type_line(session.seat, line)
                print(f"PASS {WIDTH}x{HEIGHT} desktop at {scale}x, Niri and wl_output at 120000 mHz, "
                      "Bash focused in the same window", flush=True)
            require(shell.wait(timeout=35) == 23, "Bash lost state across scale changes")
            require(niri.poll() is None and qs.poll() is None, "Desktop exited early")


def run(path, *args):
    require(len(args) >= 4, "Expected Niri, Quickshell, Linux root and dbus-daemon")
    commands = [[*args[:-4], Path(program).resolve()] for program in args[-4:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            with root_image(path) as image:
                before = digest(path)
                exercise(cwd, image, frames, errors, *commands)
                locked(path)
            log = os.pread(errors.fileno(), 1 << 20, 0)
            require(log.count(b" unmounted, ") == 1 and b"Exiting due to IPC request" in log, "Unclean shutdown")
            require(before == digest(path) and not os.listdir(cwd), "Session changed the Linux root or host")
        except Exception:
            sys.stderr.buffer.write(os.pread(errors.fileno(), 32768, 0))
            raise
    print("PASS live 2x to 1x to 2x output changes, keyboard input and persistent Linux Bash state")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
