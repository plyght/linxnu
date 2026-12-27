import errno
import fcntl
import os
import re
import select
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from session import client_env, command_stream, command_terminal, root_image, shared_root
from shared_root import CWD, call

PROMPT = b"linxnu> "


def require(value, reason):
    if not value:
        raise ValueError(reason)


def exchange(terminal, keys, expected=PROMPT):
    if keys:
        require(terminal.write(keys) == len(keys), "Short private terminal write")
    end = time.monotonic() + 20
    data = bytearray()
    while True:
        text = data.replace(b"\x1b[?2004h", b"").replace(b"\x1b[?2004l\r", b"")
        if expected in text:
            return bytes(text)
        ready = select.select([terminal], [], [], max(0, end - time.monotonic()))[0]
        require(ready and len(data) < 65536, f"Missing {expected!r} after {data[-256:]!r}")
        part = terminal.read(4096)
        require(part, "Interactive Bash closed early")
        data.extend(part)


def exit_shell(terminal, shell):
    require(terminal.write(b"exit 0\r") == 7, "Could not submit exit")
    until = time.monotonic() + 20
    output = bytearray()
    while shell.poll() is None and time.monotonic() < until:
        if not select.select([terminal], [], [], 0.1)[0]:
            continue
        try:
            data = terminal.read(4096)
        except OSError as exc:
            if exc.errno != errno.EIO:
                raise
            break
        if not data:
            break
        output.extend(data)
        require(len(output) <= 65536, "Unexpected terminal output during exit")
    require(shell.wait(timeout=max(0, until - time.monotonic())) == 0,
            f"Interactive shell exit failed after {output[-128:]!r}")


def refused(command, cwd, errors):
    left, right = socket.socketpair()
    with left, right:
        args = [*command, "--command-pty", str(right.fileno())]
        master, slave = os.openpty()
        try:
            before = termios.tcgetattr(slave)
            for source, private in ((left, False), (slave, True)):
                result = subprocess.run(args, cwd=cwd, pass_fds=[right.fileno()], env=client_env(),
                                        stdin=source, stdout=source, stderr=errors, timeout=10,
                                        start_new_session=private)
                require(result.returncode == 64, "Accepted untrusted terminal setup")
            require(termios.tcgetattr(slave) == before, "Changed an unrelated terminal")
        finally:
            os.close(master)
            os.close(slave)


def start_tee(terminal, shell):
    fd = terminal.fileno()
    first = exchange(terminal, b"tee\r", b"tee\r\n")
    end = time.monotonic() + 20
    while os.tcgetpgrp(fd) == shell.pid:
        if time.monotonic() >= end:
            last = first
            if select.select([terminal], [], [], 0)[0]:
                try:
                    last += terminal.read(4096)
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise
            raise ValueError(f"Bash did not hand off the terminal, shell={shell.poll()} after {last[-256:]!r}")
        time.sleep(0.005)
    group = os.tcgetpgrp(fd)
    require(group > 0 and group != shell.pid and os.getsid(group) == shell.pid and
            os.getpgid(group) == group, "Linux utility lacks a private foreground group")
    exchange(terminal, b"marker\r", b"marker\r\nmarker\r\n")
    return group


def editor(terminal, shell, *, persistent=False):
    fd = terminal.fileno()
    path = b"/home/linxnu/editor-note" if persistent else b"/tmp/note"
    output = exchange(terminal, b"TERM=xterm-256color mg -n " + path + b"\r", b"(New file)")
    require(b"\x1b[?1049h" in output and b"Mg:" in output and os.tcgetpgrp(fd) != shell.pid,
            "Mg did not open the alternate screen in the foreground")
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 27, 86, 0, 0))
    exchange(terminal, b"", b"\x1b[26;1H\x1b[7m")
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 31, 91, 0, 0))
    resized = exchange(terminal, b"", b"\x1b[30;1H")
    resized += exchange(terminal, b"aurora\rdesktop\x01linux \x05\r\x18\x13", b"Wrote " + path)
    require(re.search(rb"\x1b\[30;1H\x1b\[7m[^\x1b]{91}\x1b\[27m", resized),
            "Mg did not redraw its 91-column status line on row 30 after SIGWINCH")
    output = exchange(terminal, b"\x18\x03")
    require(b"\x1b[?1049l" in output and os.tcgetpgrp(fd) == shell.pid,
            "Mg did not restore Bash and the original screen")
    output = exchange(terminal, b"echo editor=$?; cat " + path + b"\r")
    require(b"\neditor=0\r\naurora\r\nlinux desktop\r\n" in output, "Saved document did not match the edit")
    print(f"PASS installed Mg resized to 31 rows and 91 columns, edited two lines, saved {path.decode()} and restored Bash")


def follow_file(terminal, shell, peer):
    exchange(terminal, b"echo first > /tmp/follow; tail -s 45 -f /tmp/follow\r", b"\nfirst\r\n")
    require(not select.select([terminal], [], [], 0.15)[0], "Unexpected output before an append")
    call(peer, 56, CWD, 0o2001, body=b"/tmp/follow\0")
    try:
        for data in (b"first change", b"second change"):
            call(peer, 64, body=data + b"\n", expected=len(data) + 1)
            expected = data + b"\r\n"
            require(exchange(terminal, b"", expected) == expected, "Unexpected bytes from tail")
    finally:
        call(peer, 57)
    exchange(terminal, b"\x03")
    require(os.tcgetpgrp(terminal.fileno()) == shell.pid and
            b"\nstatus=130\r\n" in exchange(terminal, b"echo status=$?\r"), "Failed to interrupt tail")
    print("PASS tail -f followed two changes from another Linux client before its 45 second polling interval")


def shell_ready(terminal, shell):
    fd = terminal.fileno()
    exchange(terminal, b"")
    require(os.getsid(shell.pid) == os.getpgid(shell.pid) == shell.pid and
            shell.pid != os.getsid(0) and not os.get_inheritable(fd), "Missing private PTY session")
    require(os.tcgetpgrp(fd) == shell.pid, "Bash did not own the foreground")
    mode = termios.tcgetattr(fd)
    require(not mode[3] & (termios.ICANON | termios.ECHO), "Readline did not take over input")
    output = exchange(terminal, b"[[ -t 0 && -t 1 && -t 2 && $TERM = xterm-256color ]] && "
                                b"echo version=$BASH_VERSION flags=$-\r")
    require(re.search(rb"\nversion=5\.\S+ flags=\w*i\w*m\w*\r?\n", output), "No interactive Bash")


def exercise(command, cwd, errors, image):
    with shared_root(command, image, cwd, errors) as root, command_terminal(
            command, root, cwd, errors) as (terminal, shell):
        fd = terminal.fileno()
        shell_ready(terminal, shell)
        output = exchange(terminal, b"echo edted\x02\x02\x02i\x05\r")
        require(b"\nedited\r\n" in output, "Bash line editing failed")
        require(b"\nedited\r\n" in exchange(terminal, b"\x10\r"), "Bash history failed")
        exchange(terminal, b"read -r -p 'ready> ' answer; echo got=$answer\r", b"\nready> ")
        require(b"\ngot=a b\r\n" in exchange(terminal, b"a b\r"), "Interactive read failed")
        start_tee(terminal, shell)
        exchange(terminal, b"\x03")
        require(os.tcgetpgrp(fd) == shell.pid, "Bash did not reclaim the terminal")
        expected = f"\nstatus=130 shell={shell.pid}\r\n".encode()
        require(expected in exchange(terminal, b"echo status=$? shell=$$\r"), "Unexpected SIGINT result")
        require(b"\n42\r\n" in exchange(terminal, b"seq 42 42\r"), "Post-interrupt command failed")
        output = exchange(terminal, b"seq 2 3 | wc -l\r")
        require(b"\n2\r\n" in output and os.tcgetpgrp(fd) == shell.pid, "Foreground pipeline failed")
        output = exchange(terminal, b"seq 42 42 & wait $!; echo done=$?\r")
        require(b"\n42\r\n" in output and b"\ndone=0\r\n" in output and
                os.tcgetpgrp(fd) == shell.pid, "Background command or wait failed")
        follow_file(terminal, shell, root[0])
        editor(terminal, shell)
        exit_shell(terminal, shell)
        print("PASS private Bash PTY, Readline editing and history, read, tee interrupted, status 130, pipeline and wait")
    with shared_root(command, image, cwd, errors) as root, command_terminal(
            command, root, cwd, errors) as (terminal, shell):
        shell_ready(terminal, shell)
        group = start_tee(terminal, shell)
    try:
        os.getpgid(group)
    except ProcessLookupError:
        print("PASS closed terminal reaped its foreground command")
    else:
        raise ValueError("Terminal left an unfinished Linux command")
    with shared_root(command, image, cwd, errors) as root, command_stream(
            command, root, cwd, errors) as (client, shell):
        client.settimeout(20)
        client.sendall(b"[[ ! -t 0 && ! -t 1 && ! -t 2 ]] && echo stream; exit 0\n")
        with client.makefile("rb") as stream:
            require(stream.read(100) == b"stream\n", "Socket command mode changed")
        require(shell.wait(timeout=20) == 0, "Socket shell exit failed")


def run(path, *args):
    command = [*args[:-1], Path(args[-1]).resolve()]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as errors:
        try:
            refused(command, cwd, errors)
            with root_image(path) as image:
                exercise(command, cwd, errors, image)
            require(not os.listdir(cwd), "Terminal wrote to the host directory")
        finally:
            errors.seek(0)
            log = errors.read(16384)
            sys.stderr.buffer.write(log)
        require(log.count(b" unmounted, ") == 3, "Missing clean root unmount")
    print("PASS terminal setup restrictions and original socket commands")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
