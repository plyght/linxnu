import os
import socket
import struct
import sys
import tempfile
from pathlib import Path

from volumes import digest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from session import root_image, shared_root

HEADER = struct.Struct("<7q")
REPLY = struct.Struct("<qQ")
LOCK = struct.Struct("<hh4xqqi4x")
CWD = -100


def read(sock, length):
    data = bytearray()
    while len(data) < length:
        chunk = sock.recv(length - len(data))
        if not chunk:
            raise ValueError("Unexpected shutdown during filesystem request")
        data.extend(chunk)
    return bytes(data)


def receive(sock, expected):
    status, count = REPLY.unpack(read(sock, REPLY.size))
    if status != expected or count > 32768:
        raise ValueError(f"Expected Linux result {expected}, received {status} and {count} bytes")
    return read(sock, count)


def call(sock, nr, a=0, b=0, c=0, body=b"", expected=0):
    sock.sendall(HEADER.pack(nr, a, b, c, 0, 0, len(body)) + body)
    return receive(sock, expected)


def exercise(root):
    first, second, last = root
    for channel in root:
        channel.settimeout(20)
    path = b"/tmp/desktop-check\0"
    opening = HEADER.pack(56, CWD, 2, 0, 0, 0, len(path))
    second.sendall(opening[:1])
    call(first, 56, CWD, 0o302, 0o600, path)
    payload = bytes(range(256)) * 128
    call(first, 64, body=payload, expected=len(payload))
    call(last, 63, 0, 1, expected=-9)
    second.sendall(opening[1:] + path[:2])
    call(first, 49, CWD, body=b"/tmp\0")
    call(last, 49, CWD, body=b"/etc\0")
    second.sendall(path[2:])
    receive(second, 0)
    for channel, working in zip(root, (b"/tmp\0", b"/\0", b"/etc\0")):
        if call(channel, 17, 0, 4096, expected=len(working)) != working:
            raise ValueError("Working directory leaked between clients")
    if call(second, 63, 0, len(payload), expected=len(payload)) != payload:
        raise ValueError("Temporary data did not cross the shared mount")
    call(second, 63, 0, 1)
    call(last, 56, CWD, 1, body=b"/etc/xdg/niri/config.kdl\0", expected=-30)
    call(last, 437, CWD, 0o4000, 5, path, -18)
    call(last, 437, CWD, 0o4010, 5, path, -22)
    call(last, 437, CWD, 0o4000, 0, path, -22)
    call(last, 437, CWD, 0o4000, 5, b"/etc/xdg/niri/config.kdl\0")
    if len(call(last, 44)) != 120 or len(call(last, 80)) != 128:
        raise ValueError("Missing Linux descriptor metadata")
    lock = LOCK.pack(1, 0, 0, 0, 0)
    call(first, 25, 0, 6, body=lock)
    call(second, 25, 0, 6, body=lock, expected=-11)
    if LOCK.unpack(call(second, 25, 0, 5, body=lock))[0] != 1:
        raise ValueError("A second client failed to detect an existing writer")
    call(first, 57)
    call(second, 25, 0, 6, body=lock)
    first.sendall(HEADER.pack(63, 0, 0, 0, 0, 0, 32769))
    if first.recv(1):
        raise ValueError("Oversized request accepted")
    last.sendall(opening[:20])
    last.shutdown(socket.SHUT_WR)
    if last.recv(1):
        raise ValueError("Truncated request accepted")
    if call(second, 67, 0, 16, 1000, expected=16) != payload[1000:1016]:
        raise ValueError("Healthy client lost access to the Linux mount")
    call(second, 57)


def test(path, command):
    before = digest(path)
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as errors:
        try:
            with root_image(path) as image, shared_root(command, image, cwd, errors) as root:
                exercise(root)
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:2048])
        if os.listdir(cwd) or digest(path) != before or log.count(b" unmounted, ") != 1:
            raise ValueError("Expected one clean unmount and an unchanged host directory and image")
    print(f"PASS {path.name} shared temporary files, independent handles and locks, interrupted requests")


if __name__ == "__main__":
    test(Path(sys.argv[1]), [*sys.argv[2:-1], Path(sys.argv[-1]).resolve()])
