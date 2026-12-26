import os
import sys
import tempfile
import time
from pathlib import Path

from app_menu import choose, closed, open_menu
from applications import available, requests
from desktop_commands import KEYS, WIDTH, bash_prompt, captures, dismiss, locked, require, send_input, type_line
from foot import focused
from launch import desktop_clients
from private_bus import session_bus
from session import desktop, root_image, session_owner, shared_root
from volumes import digest


def check_requests():
    names = ("foot", "mg", "weston-simple-shm")
    tail, result = requests(b"", b"fo", names)
    require(tail == b"fo" and not result, "Partial application name escaped the buffer")
    tail, result = requests(tail, b"ot\nmg\nwest", names)
    require(tail == b"west" and result == ["foot", "mg"], "Merged requests were lost")
    for invalid in (b"mg /tmp/a\n", b"mg;exit\n", b"\n", b"/usr/bin/foot\n", b"weston-simple-egl\n",
                    b"mg\0\n", b"\xff\n", b"x" * 64):
        try:
            requests(b"", invalid, names)
        except ValueError:
            continue
        raise ValueError(f"Accepted unexpected request {invalid!r}")
    print("PASS partial and combined app requests, refused arguments and unavailable programs")


def exercise(cwd, image, frames, errors, compositor, panel, bash, daemon):
    names = available(bash)
    require(names == ("foot", "mg", "weston-simple-shm", "weston-simple-egl"), "Incomplete application menu")
    with shared_root(bash, image, cwd, errors, user="linxnu") as root, session_bus(
            daemon, cwd, errors, identity=session_owner(root, "linxnu")) as bus, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri)
        dismiss(session, stream, next(stream))
        with desktop_clients(session, root, bus, cwd, errors, bash, panel, applications=names) as (qs, shell):
            original = focused(session, qs, shell, "org.quickshell", 1)
            bash_prompt(stream, shell, qs)
            open_menu(session, stream, len(names))
            choose(session, names.index("mg"))
            closed(session, stream)
            editor = focused(session, qs, shell, "foot", 2)
            require(editor["workspace_id"] == original["workspace_id"], "Mg opened on the wrong workspace")
            deadline = time.monotonic() + 65
            for frame in stream:
                bar = frame.count(bytes.fromhex("ffffffff"), 96 * WIDTH * 4)
                if bar > 3000 and frame.count(bytes.fromhex("242424ff")) > 180000:
                    break
                require(time.monotonic() < deadline, "The Mg status bar did not appear")
            print("PASS Pond opened Mg beside the running Bash window", flush=True)
            type_line(session.seat, "nested note")
            send_input(session.seat, [(1, 29, 1), *((1, KEYS[c], value) for c in "xsxc" for value in (1, 0)),
                                      (1, 29, 0)])
            restored = focused(session, qs, shell, "org.quickshell", 1)
            require(restored["id"] == original["id"], "Application launch replaced the Bash window")
            type_line(session.seat, 'test "$USER" = linxnu && test "$PWD" = /home/linxnu && '
                      'test -O /tmp/note && test "$(cat /tmp/note)" = "nested note" && exit 43; exit 44')
            require(shell.wait(timeout=40) == 43, "Bash could not read the document saved in Mg")
            require(niri.poll() is None and qs.poll() is None, "Exiting the editor also closed the desktop")
            print("PASS original non-root Bash owned and read the exact saved document on the same mount", flush=True)


def run(path, *args):
    check_requests()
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
        require(log.count(b" unmounted, ") == 1 and b"Exiting due to IPC request" in log, "Unclean menu shutdown")
        require(b"/run/user/1100/quickshell/by-id/" in log and b"ERROR quickshell.paths" not in log,
                "The panel could not use the private Linux runtime directory")
        require(not os.listdir(cwd) and before == digest(path), "Host directory or Linux root changed")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
