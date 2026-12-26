import concurrent.futures
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from private_bus import session_bus


def require(ok, message):
    if not ok:
        raise ValueError(message)


def call(bus, client, cwd, errors, endpoint, method, *args, success=True):
    name = "org.freedesktop." + endpoint
    arguments = ["call", "--session", "--dest", name, "--object-path", "/org/freedesktop/" + endpoint,
                 "--method", name + "." + method, *args]
    with bus.client(client, arguments, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=errors) as process:
        output, _ = process.communicate(timeout=20)
        require(process.returncode == (0 if success else 1), f"D-Bus {endpoint}.{method} failed")
        return output.strip()


def identity(bus, send, cwd, errors, number, *, uid=None):
    name = f"org.linxnu.Client{number}"
    field = "ProcessID" if uid is None else "User"
    arguments = ["--session", "--sender=" + name, "--dest=org.freedesktop.DBus", "--type=method_call",
                 "--print-reply", "/org/freedesktop/DBus", "org.freedesktop.DBus.GetConnectionUnix" + field,
                 "string:" + name]
    with bus.client(send, arguments, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=errors) as process:
        output, _ = process.communicate(timeout=20)
        expected = process.pid if uid is None else uid
        require(process.returncode == 0 and output.rstrip().endswith(f"uint32 {expected}".encode()),
                "Incorrect Linux peer " + field)
        match = re.search(rb" destination=(:[0-9]+\.[0-9]+) ", output)
        require(match, "Missing D-Bus identity")
        return match[1]


def refuse(daemon, send, cwd, errors):
    for app, option in ((daemon, "--bus-control"), (send, "--bus-fd")):
        with tempfile.TemporaryFile() as regular:
            fd = regular.fileno()
            result = subprocess.run([*app, option, str(fd), "1"], pass_fds=[fd], timeout=10, cwd=cwd,
                                    stdout=subprocess.PIPE, stderr=errors, stdin=subprocess.DEVNULL)
            require(result.returncode == 64 and not result.stdout, "Accepted a regular bus channel")
    with session_bus(daemon, cwd, errors) as bus, tempfile.TemporaryFile() as regular:
        require(socket.send_fds(bus.control, [struct.pack("<i", os.getpid())], [regular.fileno()]) == 4,
                "Invalid connection test setup")
        require(bus.control.recv(1) == b"", "Accepted a regular file as a bus peer")


def owned(daemon, send, client, cwd, errors):
    for invalid in ((0, 1101), (1100, -1), (1 << 31, 1101), (True, 1101), (1100,), ("*", 1101)):
        try:
            with session_bus(daemon, cwd, errors, identity=invalid):
                raise AssertionError("Accepted an invalid bus owner")
        except ValueError as error:
            require("UID" in str(error), "Unexpected bus owner failure")
    with session_bus(daemon, cwd, errors, identity=(1100, 1101)) as bus:
        for record in ((), (1100, 1100), (1101, 1101)):
            host, remote = socket.socketpair(type=socket.SOCK_DGRAM)
            left, right = socket.socketpair()
            with host, remote, left, right:
                request = struct.pack("<ii" + "i" * len(record), os.getpid(), 1, *record)
                socket.send_fds(remote, [request], [left.fileno()])
                try:
                    bus.receive(host, os.getsid(0))
                except ValueError as error:
                    require("owner" in str(error), "Unexpected command bus failure")
                    continue
                raise AssertionError("Accepted a different Linux command owner")
        info = call(bus, client, cwd, errors, "DBus", "GetConnectionCredentials", "org.freedesktop.DBus")
        require(b"'UnixUserID': <uint32 1100>" in info and
                f"'ProcessID': <uint32 {bus.daemon.pid}>".encode() in info, "Wrong daemon identity")
        identity(bus, send, cwd, errors, 1, uid=1100)
        identity(bus, send, cwd, errors, 2)
    print("PASS private Arch D-Bus for Linux UID 1100, GID 1101 and refusal of mismatched owners")


def exercise(daemon, send, client, cwd, errors):
    with session_bus(daemon, cwd, errors) as bus:
        def query(method, *args):
            return call(bus, client, cwd, errors, "DBus", method, *args)

        first = query("GetId")
        require(re.fullmatch(rb"\('[0-9a-f]{32}',\)", first), "Malformed D-Bus ID")
        require(b"org.freedesktop.DBus" in query("ListNames"), "Missing session broker")
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            results = [pool.submit(identity, bus, send, cwd, errors, n) for n in range(6)]
            require(len({result.result() for result in results}) == 6, "Repeated peer identity")
        require(first == query("GetId"), "Session changed between Linux clients")
        require(b"org.linxnu.Client" not in query("ListNames"), "Leaked client names")
        require(b"'org.freedesktop.systemd1'" not in query("ListActivatableNames"), "Unexpected activation")
    require(bus.daemon.returncode == 0, "Unclean Linux bus shutdown")
    with session_bus(daemon, cwd, errors) as bus:
        require(first != query("GetId"), "Reused Linux bus identity")
    refuse(daemon, send, cwd, errors)


def run(*args):
    require(len(args) >= 3, "Expected daemon, dbus-send and gdbus commands")
    commands = [[*args[:-3], Path(path).resolve()] for path in args[-3:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as errors:
        try:
            exercise(*commands, cwd, errors)
            owned(*commands, cwd, errors)
            require(not os.listdir(cwd), "Session bus wrote to the host directory")
        except Exception:
            errors.seek(0)
            sys.stderr.buffer.write(errors.read(4096))
            raise
    print("PASS Arch D-Bus, concurrent client identities, isolation, invalid peers and clean shutdown")


if __name__ == "__main__":
    run(*sys.argv[1:])
