import os
import socket
import struct
import sys
import tempfile
import time
from pathlib import Path

from desktop_commands import KEYS, WIDTH, captures, dismiss, locked, require, send_input, type_line
from applications import TERMINAL, fork_connection
from launch import desktop_clients
from private_bus import session_bus
from selection_text import exchange
from quickshell import LAYER
from session import command_stream, desktop, root_image, session_owner, shared_root
from shared_root import CWD, HEADER, REPLY, read
from volumes import digest
from wayland_text import text_selection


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


def editor(seat, stream, *, save_home=False):
    def screen(opened):
        deadline = time.monotonic() + 65
        for frame in stream:
            require(time.monotonic() < deadline, "Missing Mg screen transition")
            white = frame.count(bytes.fromhex("ffffffff"), 96 * WIDTH * 4)
            if frame.count(bytes.fromhex("242424ff")) > 240000 and (white > 3000 if opened else white < 1000):
                return

    path = "pond-note" if save_home else "/tmp/note"
    type_line(seat, f"umask 077; mg -n {path}")
    screen(True)
    type_line(seat, "aurora desktop")
    send_input(seat, [(1, 29, 1), *((1, KEYS[c], value) for c in "xsxc" for value in (1, 0)), (1, 29, 0)])
    screen(False)
    type_line(seat, f'test $? -eq 0 && test "$(cat {path})" = "aurora desktop" && echo $((6*7)) >/tmp/answer')


def wait_for_output(peer, name, shell):
    path = b"/tmp/" + name + b"\0"
    deadline = time.monotonic() + 90
    peer.settimeout(10)
    while shell.poll() is None and time.monotonic() < deadline:
        peer.sendall(HEADER.pack(79, CWD, 0x100, 0, 0, 0, len(path)) + path)
        status, count = REPLY.unpack(read(peer, REPLY.size))
        if (status, count) == (0, 128):
            if struct.unpack_from("<q", read(peer, count), 48)[0] > 0:
                return
        elif (status, count) != (-2, 0):
            raise ValueError(f"Foot output check for {name!r} returned {status}, {count}")
        time.sleep(0.05)
    raise ValueError(f"Foot command produced no output in /tmp/{name.decode()}")


def clipboard(session, peer, shell):
    with text_selection(session) as selection:
        type_line(session.seat, 'echo yes >/tmp/clipready; read -r -n 6 text && test "$text" = clip86 && '
                  r"printf '\033]52;c;bGludXg4Ng==\a'")
        wait_for_output(peer, b"clipready", shell)
        selection.offer(b"clip86")
        keys = (29, 42, KEYS["v"])
        send_input(session.seat, [(1, k, 1) for k in keys] + [(1, k, 0) for k in reversed(keys)])
        deadline = time.monotonic() + 20
        while selection.source is not None:
            require(time.monotonic() < deadline and shell.poll() is None, "Foot did not replace the test selection")
            time.sleep(0.05)
        require(selection.read() == b"linux86", "Wrong selection returned by Foot")
    print("PASS Foot pasted a Wayland selection into Bash and returned a new selection", flush=True)


def scroll(session, root, bus, cwd, errors, bash, qs, stream):
    output = session.request("Outputs")["Outputs"]["winit"]
    mode = output["modes"][output["current_mode"]]
    require((mode["width"], mode["height"]) == (1024, 768), "Expected the fixed terminal test output")
    prefix = TERMINAL.replace(b"max-shm-pool-size-mb=0 ", b"max-shm-pool-size-mb=32 ")
    require(prefix != TERMINAL, "Expected the adaptive terminal options")
    prefix = prefix.replace(b"--config=/dev/null ", b"--config=/tmp/missing-foot.ini ")
    command = (prefix + b"/usr/bin/bash --noprofile --norc -c '"
               b'printf "\\n%.0s" {1..85}; printf "\\033[48;2;0;255;0m%32s\\033[m\\n\\033[48;2;255;0;255m%32s\\033[m" x x; '
               b"for i in 1 2 3 4; do read -r || exit 2; done'\n")
    with command_stream(bash, root, cwd, errors, bus=bus, compositor=session) as (client, shell):
        client.sendall(command)
        client.shutdown(socket.SHUT_WR)
        focused(session, qs, shell, "foot", 1)
        green = bytes.fromhex("00ff00ff") * 100
        magenta = bytes.fromhex("ff00ffff") * 100

        def band(frame, stripe):
            return frame.find(stripe, 96 * WIDTH * 4) // (WIDTH * 4), frame.rfind(stripe) // (WIDTH * 4)

        origin = height = None
        for step in range(4):
            if step:
                type_line(session.seat, "")
            deadline = time.monotonic() + 45
            last = None
            for frame in stream:
                require(time.monotonic() < deadline and shell.poll() is None,
                        f"Foot scroll step {step} failed, origin={origin}, height={height}, last rows={last}")
                last = band(frame, green), band(frame, magenta)
                (start, end), (below, bottom) = last
                rows = end - start + 1
                if start < 0 or rows < 10 or below != end + 1 or bottom - below + 1 != rows:
                    continue
                if frame.count(bytes.fromhex("242424ff")) < 240000:
                    continue
                if step == 0:
                    origin, height = start, rows
                if start == origin - step * height and rows == height:
                    break
        type_line(session.seat, "")
        require(shell.wait(timeout=40) == 0, "Scrolling terminal failed")
        client.settimeout(10)
        with client.makefile("rb") as stream:
            log = stream.read(16384)
        require(b"/tmp/missing-foot.ini: failed to open" in log, "Foot did not print the startup notification")
        require(b"FALLOC_FL_PUNCH_HOLE" not in log and b"failed to trim SHM" not in log,
                "Foot could not discard shared pages")
        print(f"PASS Foot printed a startup warning and scrolled three {height}-pixel rows using a 32 MiB pool", flush=True)


def exercise(cwd, image, frames, errors, compositor, panel, bash, daemon, *, writer=None):
    user = "linxnu" if writer else None
    with shared_root(writer or bash, image, cwd, errors, user=user) as root, session_bus(
            daemon, cwd, errors, identity=session_owner(root, user)) as bus, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri)
        dismiss(session, stream, next(stream))
        with fork_connection(root.shell) as observer, desktop_clients(
                session, root, bus, cwd, errors, bash, panel, foot=True) as (qs, shell):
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
                if not writer:
                    exchange(session)
                    clipboard(session, observer, shell)
                editor(session.seat, stream, save_home=bool(writer))
                wait_for_output(observer, b"answer", shell)
                type_line(session.seat, "niri msg -j version >/tmp/niri")
                wait_for_output(observer, b"niri", shell)
                type_line(session.seat, "d=org.freedesktop.DBus; gdbus call --session -d $d -o /org/freedesktop/DBus "
                          "-m $d.GetId >/tmp/bus")
                wait_for_output(observer, b"bus", shell)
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
            if not writer:
                observer.setblocking(True)
                scroll(session, root._replace(shell=observer), bus, cwd, errors, bash, qs, stream)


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
