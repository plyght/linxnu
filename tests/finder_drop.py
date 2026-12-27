import os
import socket
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from file_drop import drops
from file_export import file_channel
from home_files import Info, READ
from session import filesystem_request, session_owner
from shared_root import CWD, call
from winit import require

NAME = b"Finder test.bin"
CONTENT = bytes(range(256)) * 256 + b"\0"


def verify_copy(peer):
    fd, _ = filesystem_request(peer, 56, CWD, READ, 0, body=NAME + b"\0")
    require(fd >= 0, "Missing Finder document in the mounted home")
    try:
        info = Info.parse(call(peer, 80, fd))
        require((info.mode, info.links, info.uid, info.gid) == (0o100600, 1, 1100, 1101),
                "Unexpected Finder document ownership or permissions")
        require(info.size == len(CONTENT), "Unexpected Finder document size")
        for offset in range(0, len(CONTENT), 32768):
            chunk = CONTENT[offset:offset + 32768]
            data = call(peer, 67, fd, len(chunk), offset, expected=len(chunk))
            require(data == chunk, "Finder document contents changed")
        require(Info.parse(call(peer, 80, fd)) == info, "Finder document changed during verification")
        return info
    finally:
        call(peer, 57, fd)


def transfer(root, peer):
    identity = session_owner(root, "linxnu")
    call(peer, 56, CWD, READ, 0, NAME + b"\0", expected=-2)
    with tempfile.TemporaryDirectory() as folder, file_channel(True) as (listener, mac), drops(
            root.shell, identity, listener, writable=True):
        mac.settimeout(30)

        def send(number, name, descriptors, expected):
            key = struct.pack("<I", number)
            record = b"I" + key + name
            sent = socket.send_fds(mac, [record], descriptors) if descriptors else mac.send(record)
            require(sent == len(record), "Short Finder request")
            require(mac.recv(512) == expected + key, "Unexpected Finder transfer result")

        source = Path(folder) / "mac.bin"
        source.write_bytes(CONTENT)
        if sys.platform == "darwin":
            fd = mac.fileno()
            subprocess.run([Path("build/test-file-drop").resolve(), str(fd)], cwd=folder, pass_fds=[fd],
                           check=True, timeout=70)
            print("PASS AppKit file URL to the mounted Linux home through the private drop channel", flush=True)
        else:
            with source.open("rb") as handle:
                send(1, NAME, [handle.fileno()], b"S")
        before = verify_copy(peer)
        source.write_bytes(b"Do not overwrite")
        with source.open("rb") as handle:
            fd = handle.fileno()
            send(2, NAME, [fd], b"C")
            send(3, b"../outside", [fd], b"E")
            send(4, b".hidden", [fd], b"E")
            send(5, b"extra", [fd, fd], b"E")
            send(6, b"missing", [], b"E")
        with source.open("r+b") as handle:
            send(7, b"writable", [handle.fileno()], b"E")
        require(source.read_bytes() == b"Do not overwrite", "The source on the Mac changed")
        require(verify_copy(peer) == before, "A second drop replaced the existing Linux file")
        for name in (b".hidden", b"extra", b"missing", b"writable"):
            call(peer, 56, CWD, READ, 0, name + b"\0", expected=-2)
    print("PASS Finder transfer preserved 65537 bytes and refused replacement and invalid requests", flush=True)


def remounted(peer):
    verify_copy(peer)
    print("PASS Finder document, mode 0600 and Linux owner after a read-only remount")
