import hashlib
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
DIGEST = 0x10000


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


def check_digests(root):
    first, second, shell = root
    path = b"/usr/lib/ld-linux-aarch64.so.1\0"
    call(first, 437, CWD, 0o4000, 5, b"/bin/sh\0", -40)
    call(first, 437, CWD, 0o4000, 5, path)
    length, = struct.unpack_from("<Q", call(first, 80), 48)
    if not 65536 < length < 1 << 20 or not length % 65536:
        raise ValueError("Expected a loader with several blocks and a partial tail")
    data = bytearray()
    for offset in range(0, length, 32768):
        size = min(32768, length - offset)
        data.extend(call(first, 67, 0, size, offset, expected=size))
    expected = b"".join(hashlib.sha256(data[i:i + 65536]).digest() for i in range(0, length, 65536))
    call(second, DIGEST, 0, length, expected=-9)
    for peer in (second, shell):
        call(peer, 437, CWD, 0o4000, 5, path)
    call(shell, DIGEST, 0, length, expected=-13)
    for token, size, result in ((-1, length, -9), (256, length, -9), (0, 0, -22), (0, -1, -22),
                                (0, (32 << 20) + 1, -22), (0, length + 1, -8), (0, length - 1, -8)):
        if call(first, DIGEST, token, size, expected=result):
            raise ValueError("Invalid digest request returned bytes")
    for a, b, c in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
        first.sendall(HEADER.pack(DIGEST, 0, length, a, b, c, 0))
        if receive(first, -22):
            raise ValueError("Unexpected digest arguments produced output")
    call(first, DIGEST, 0, length, body=path, expected=-22)
    if (call(first, 63, 0, 17, expected=17) != data[:17] or call(first, DIGEST, 0, length) != expected or
            call(first, 63, 0, 15, expected=15) != data[17:32] or call(second, DIGEST, 0, length) != expected):
        raise ValueError("File hashes or independent read positions changed")
    for peer in root:
        call(peer, 57)
    call(first, DIGEST, 0, length, expected=-9)
    call(first, 56, CWD, body=path)
    call(first, DIGEST, 0, length, expected=-13)
    call(first, 57)
    call(first, 437, CWD, 0o4000, 5, b"/usr/bin\0")
    call(first, DIGEST, 0, length, expected=-13)
    call(first, 57)


def exercise(root):
    first, second, last = root
    for channel in root:
        channel.settimeout(20)
    check_digests(root)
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
