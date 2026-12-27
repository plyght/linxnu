import fcntl
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from desktop_session import captures, dismiss
from nested import send_input
from niri_root import change
from session import client_env, command_stream, desktop, root_image, shared_root
from volumes import digest
from winit import WIDTH, require

KEYS = {c: start + i for start, row in (
    (2, "1234567890-="), (16, "qwertyuiop[]"), (30, "asdfghjkl;'"),
    (43, "\\zxcvbnm,./"), (57, " "), (28, "\n")
) for i, c in enumerate(row)}
SHIFT = dict(zip('!@#$%^&*()_+:"<>?|', "1234567890-=;',./\\"))


def type_line(seat, line, *, interval=0):
    events = []
    for char in line + "\n":
        shifted = char.isupper() or char in SHIFT
        code = KEYS[SHIFT.get(char, char.lower())]
        if shifted:
            events.append((1, 42, 1))
        events.extend(((1, code, 1), (1, code, 0)))
        if shifted:
            events.append((1, 42, 0))
        if interval and char != "\n":
            send_input(seat, events)
            events.clear()
            time.sleep(interval)
    send_input(seat, events)


def output_rows(frame, *, top=96, bottom=680):
    lines = []
    previous = -10
    for y in range(top, bottom):
        start = (y * WIDTH + 26) * 4
        row = frame[start:start + 440 * 4]
        if max(row[::4]) < 230:
            continue
        if y - previous > 3:
            lines.append([])
        lines[-1].append(row)
        previous = y
    return lines


def bash_prompt(stream, shell, panel, *, submitted=False, empty=None):
    deadline = time.monotonic() + 40
    background = bytes.fromhex("241810ff")
    cursor = bytes.fromhex("fff5f1ff")
    for frame in stream:
        require(time.monotonic() < deadline and shell.poll() is None and panel.poll() is None,
                "Bash input cursor did not appear")
        if frame[680 * WIDTH * 4:].count(cursor) >= 8 and frame.count(background) > 240000:
            if empty is not None and frame.count(empty) < len(frame) // 12:
                continue
            if not submitted or output_rows(frame):
                return


def locked(path):
    with path.open("rb") as independent:
        try:
            fcntl.flock(independent, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
    raise ValueError("A separate open acquired the session lock")


def reject_changed(image, compositor, bash):
    with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryFile() as errors:
        disk = Path(folder) / "changed.img"
        image.seek(0)
        with disk.open("xb") as target:
            shutil.copyfileobj(image, target)
        change(disk, "bin/niri")
        before = digest(disk)
        with root_image(disk) as altered, shared_root(bash, altered, folder, errors) as root:
            host, controller = socket.socketpair()
            with host, controller:
                control, service = controller.fileno(), root.compositor.fileno()
                result = subprocess.run([*compositor, "--session-fd", str(control), "--root-fd", str(service),
                                         "--config", "config.kdl"], pass_fds=(control, service), env=client_env(),
                                        cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, timeout=45)
        errors.seek(0)
        require(result.returncode == 125 and not result.stdout and digest(disk) == before and
                b"Linux graphical root verification failed at entry 0" in result.stderr and
                errors.read(16384).count(b" unmounted, ") == 1, "Altered shared Niri executable accepted")
        print("PASS changed Niri executable refused before shared desktop launch", flush=True)


def exercise(cwd, frames, errors, path, image, compositor, panel, bash):
    with shared_root(bash, image, cwd, errors) as root, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri)
        dismiss(session, stream, next(stream))
        with command_stream(bash, root, cwd, errors) as (client, shell), session.connection() as ipc:
            channels = {"niri": ipc, "shell": client}
            with session.application(panel, shell=True, channels=channels) as qs:
                client.close()
                ipc.close()
                deadline = time.monotonic() + 45
                for frame in stream:
                    if frame.count(bytes.fromhex("241810ff")) > 240000:
                        break
                    require(time.monotonic() < deadline, "Bash window never appeared")
                window, = session.request("Windows")["Windows"]
                require(window["title"] == "Bash" and window["is_focused"], "Bash did not have keyboard focus")
                locked(path)
                commands = ("echo $BASH_VERSION", "niri --version", "python3.14 -ISB -c 'print(6*7)'",
                            "gawk 'NR==1' /etc/xdg/niri/config.kdl", "gawk 'NR==1' /etc/xdg/quickshell/shell.qml",
                            "echo 42", "echo 'workspace \"One\"'", "echo 'import Quickshell'",
                            "seq 42 42", "test -d /tmp/quickshell/by-id && echo 42")
                for count, line in enumerate(commands, 1):
                    type_line(session.seat, line)
                    deadline = time.monotonic() + 42
                    for frame in stream:
                        lines = output_rows(frame)
                        if len(lines) >= count:
                            break
                        require(time.monotonic() < deadline and shell.poll() is None and qs.poll() is None,
                                f"No command output for {line}")
                    require(len(lines) == count, f"Unexpected response for {line}")
                    print(f"PASS Linux keyboard command {line}", flush=True)
                require(len({tuple(rows) for rows in lines[2:5]}) == 3 and lines[2:5] == lines[5:8]
                        and lines[8] == lines[9] == lines[2],
                        "Rendered Python result or Linux configuration did not match")
                send_input(session.seat, ((1, 103, 1), (1, 103, 0), (1, 28, 1), (1, 28, 0)))
                deadline = time.monotonic() + 30
                for frame in stream:
                    lines = output_rows(frame)
                    if len(lines) == len(commands) + 1 and lines[-1] == lines[-2]:
                        break
                    require(time.monotonic() < deadline, "Bash command history failed")
                type_line(session.seat, "exit 0")
                require(shell.wait(timeout=35) == 0, "Linux shell did not exit cleanly")
                locked(path)
                require(niri.poll() is None and qs.poll() is None, "Bash exit stopped the desktop")
        require(session.request("Windows") == {"Windows": []}, "Bash window survived Quickshell exit")
        locked(path)


def run(path, *args):
    require(len(args) >= 3, "Expected Niri, Quickshell and Bash executables")
    commands = [[*args[:-3], Path(binary).resolve()] for binary in args[-3:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        with root_image(path) as image:
            before = digest(path)
            try:
                exercise(cwd, frames, errors, path, image, *commands)
            finally:
                errors.seek(0)
                log = errors.read(1 << 20)
                sys.stderr.buffer.write(log[:16384])
            locked(path)
            if b"PASS ext4 unmounted," in log:
                reject_changed(image, commands[0], commands[2])
        require(not os.listdir(cwd), "The host working directory changed")
        with path.open("rb") as independent:
            fcntl.flock(independent, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(before == digest(path), "The Linux root changed")
        reports = re.findall(rb"PASS (ext4|btrfs) unmounted, [1-9]\d* reads,", log)
        require(len(reports) == 1 and b"Verified 97 Niri files" in log and
                re.search(rb"Verified 1\d\d Quickshell files on read-only Linux root", log),
                "Missing graphical checks or single clean Linux unmount")
        require(b"Exiting due to IPC request" in log and b"WARN scene" not in log, "Quickshell failed")
        require(b"Unable to set lock marker" not in log and b"Could not lock instance" not in log,
                "Quickshell could not acquire Linux file locks")
        print("PASS Bash output and history, shared read-only root, lock lifetime and clean shutdown")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
