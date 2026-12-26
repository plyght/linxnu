import os
import struct
import sys
import tempfile
import time
from pathlib import Path

from desktop_commands import KEYS, WIDTH, captures, dismiss, locked, require, send_input, type_line
from applications import fork_connection
from foot import focused, wait_for_output
from launch import desktop_clients
from private_bus import session_bus
from session import desktop, root_image, session_owner, shared_root
from shared_root import CWD, call
from volumes import digest


def contents(peer, path):
    call(peer, 56, CWD, body=path + b"\0")
    try:
        length, = struct.unpack_from("<Q", call(peer, 80), 48)
        require(0 < length <= 4096, "Unexpected file length")
        return call(peer, 63, 0, length, expected=length)
    finally:
        call(peer, 57)


def terminal(stream, shell, *, picker=False, entry=None):
    deadline = time.monotonic() + 90
    for frame in stream:
        require(shell.poll() is None and time.monotonic() < deadline, "Missing Foot file manager transition")
        if frame[:4] != bytes.fromhex("372315ff") or frame.count(bytes.fromhex("242424ff")) < 240000:
            continue
        top = frame[40 * WIDTH * 4:145 * WIDTH * 4]
        blue = bytes.fromhex("d4ac24ff")
        if (top.count(blue) >= 45) != picker:
            continue
        if picker and entry is not None:
            row = top.index(blue) // (WIDTH * 4)
            entries = top[(row + 24) * WIDTH * 4:(row + 55) * WIDTH * 4]
            if (entries.count(bytes.fromhex("ffffffff")) >= 420) != entry:
                continue
        return


def pick(session, stream, shell, peer):
    seat = session.seat
    terminal(stream, shell)
    type_line(seat, 'test "$UID:$PWD" = 1100:/home/linxnu && export XDG_CONFIG_HOME=$XDG_RUNTIME_DIR && '
              'nnn -AC -p /tmp/choice')
    terminal(stream, shell, picker=True)
    send_input(seat, [(1, 29, 1), (1, KEYS["c"], 1), (1, KEYS["c"], 0), (1, 29, 0)])
    for keys in ("hh/usr", "/lib", "/os-release"):
        type_line(seat, keys)
    wait_for_output(peer, b"choice", shell)
    require(contents(peer, b"/tmp/choice") == b"/usr/lib/os-release\n", "Wrong installed file selected")
    terminal(stream, shell)
    call(peer, 34, CWD, 0o700, body=b"/tmp/inbox\0")
    type_line(seat, 'test $? -eq 0 && cat "$(cat /tmp/choice)" >/tmp/opened && nnn -AC -p /tmp/recent /tmp/inbox')
    wait_for_output(peer, b"opened", shell)
    require(contents(peer, b"/tmp/opened") == contents(peer, b"/usr/lib/os-release"), "File contents changed")
    print("PASS nnn started in the installed home and selected the Arch release file through Foot", flush=True)
    terminal(stream, shell, picker=True, entry=False)
    path = b"/tmp/inbox/new file"
    value = b"new document\n"
    call(peer, 56, CWD, 0o302, 0o600, path + b"\0")
    call(peer, 64, body=value, expected=len(value))
    call(peer, 57)
    terminal(stream, shell, picker=True, entry=True)
    type_line(seat, "")
    wait_for_output(peer, b"recent", shell)
    require(contents(peer, b"/tmp/recent") == path + b"\n", "The picker missed a new file")
    terminal(stream, shell)
    type_line(seat, 'test $? -eq 0 && test "$(cat "$(cat /tmp/recent)")" = "new document" && exit 0; exit 43')
    require(shell.wait(timeout=90) == 0, "Foot could not read the selected document")
    print("PASS nnn displayed a live filesystem change and Bash read the selected file with a space in its name")


def exercise(cwd, image, frames, errors, compositor, panel, bash, daemon):
    with shared_root(bash, image, cwd, errors, user="linxnu") as root, session_bus(
            daemon, cwd, errors, identity=session_owner(root, "linxnu")) as bus, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri)
        dismiss(session, stream, next(stream))
        with fork_connection(root.shell) as observer, desktop_clients(
                session, root, bus, cwd, errors, bash, panel, foot=True) as (qs, shell):
            focused(session, qs, shell, "foot", 1)
            session.seat.settimeout(30)
            pick(session, stream, shell, observer)
            require(niri.poll() is None and qs.poll() is None, "Exiting the file manager stopped the desktop")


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
        require(log.count(b" unmounted, ") == 1 and b"Exiting due to IPC request" in log, "Unclean shutdown")
        require(not os.listdir(cwd) and before == digest(path), "Host directory or installed Linux image changed")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
