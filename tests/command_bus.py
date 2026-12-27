import os
import re
import socket
import struct
import sys
import tempfile
from pathlib import Path

from interactive import command_stream, command_terminal, exchange, exit_shell, require, root_image, shared_root
from session_bus import call, session_bus
from volumes import digest

QUERY = (b"gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus "
         b"--method org.freedesktop.DBus.GetId")
SCRIPT = b"""set -e
test -z "${WAYLAND_DISPLAY+x}${XDG_SESSION_TYPE+x}"
echo "$DBUS_SESSION_BUS_ADDRESS"
for name in One Two; do
    dbus-send --session --sender=org.linxnu.$name --dest=org.freedesktop.DBus --print-reply \
        /org/freedesktop/DBus org.freedesktop.DBus.GetConnectionUnixProcessID string:org.linxnu.$name >/tmp/reply &
    child=$!
    wait "$child"
    cat /tmp/reply
    echo "child=$child"
done
""" + QUERY + b""" | cat
if dbus-send --system --dest=org.freedesktop.DBus --print-reply /org/freedesktop/DBus org.freedesktop.DBus.ListNames; then
    exit 5
fi
echo done
exit 0
"""


def invalid(bus):
    request = struct.pack("<ii", os.getpid(), 1)
    for payload, count, kind in ((b"?", 1, socket.SOCK_STREAM), (struct.pack("<ii", 0, 1), 1, socket.SOCK_STREAM),
                                 (struct.pack("<ii", os.getpid(), 2), 1, socket.SOCK_STREAM),
                                 (struct.pack("<ii", os.getpid(), 3), 1, socket.SOCK_STREAM),
                                 (struct.pack("<ii", os.getpid(), 4), 1, socket.SOCK_STREAM),
                                 (struct.pack("<ii", os.getpid(), 8), 1, socket.SOCK_STREAM),
                                 (request, 2, socket.SOCK_STREAM), (request, 1, socket.SOCK_DGRAM)):
        host, remote = socket.socketpair(type=socket.SOCK_DGRAM)
        left, right = socket.socketpair(type=kind)
        with host, remote, left, right:
            socket.send_fds(remote, [payload], [left.fileno()] * count)
            try:
                bus.receive(host, os.getsid(0))
            except ValueError:
                continue
            raise ValueError("Invalid command connection accepted")


def exercise(image, cwd, errors, command, daemon, client):
    with session_bus(daemon, cwd, errors) as bus:
        invalid(bus)
        identity = call(bus, client, cwd, errors, "DBus", "GetId")
        with shared_root(command, image, cwd, errors) as root, command_stream(
                command, root, cwd, errors, bus=bus) as (channel, shell):
            channel.settimeout(30)
            channel.sendall(SCRIPT)
            with channel.makefile("rb") as stream:
                output = stream.read(65536)
            peers = re.findall(rb" destination=(:[0-9]+\.[0-9]+) .*\n\s+uint32 (\d+)\nchild=(\d+)\n", output)
            require(output.startswith(b"unix:path=/tmp/linxnu-bus\n") and output.endswith(b"done\n") and
                    shell.wait(timeout=10) == 0 and identity in output, f"Failed shell bus exchange {output[-512:]!r}")
            require(len(peers) == 2 and len({p[0] for p in peers}) == 2 and
                    all(a == b and int(a) != shell.pid for _, a, b in peers), "Wrong child identity")
        with shared_root(command, image, cwd, errors) as root, command_terminal(
                command, root, cwd, errors, bus=bus) as (terminal, shell):
            exchange(terminal, b"")
            require(identity in exchange(terminal, QUERY + b"\r"), "Terminal did not reach the desktop bus")
            exit_shell(terminal, shell)
        with shared_root(command, image, cwd, errors) as root, command_stream(
                command, root, cwd, errors) as (channel, shell):
            channel.sendall(b"test -z \"$DBUS_SESSION_BUS_ADDRESS\" || exit 20\n"
                            b"DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/linxnu-bus " + QUERY +
                            b" && exit 21\nexit 0\n")
            require(shell.wait(timeout=25) == 0, "Unenrolled shell reached the desktop bus")
        names = call(bus, client, cwd, errors, "DBus", "ListNames")
        require(b"org.linxnu." not in names, "Command retained its bus name after exit")


def run(path, *args):
    require(len(args) >= 3, "Expected command bundle, daemon and client")
    commands = [[*args[:-3], Path(name).resolve()] for name in args[-3:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as errors, root_image(path) as image:
        before = digest(path)
        try:
            exercise(image, cwd, errors, *commands)
        except Exception:
            errors.seek(0)
            sys.stderr.buffer.write(errors.read(4096))
            raise
        require(digest(path) == before and not os.listdir(cwd), "Command bus wrote to disk")
    print(f"PASS {path.stem} installed D-Bus clients, child PIDs, pipeline, interactive Bash and isolated shell")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
