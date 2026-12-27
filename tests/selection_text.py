import os
import select
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import wayland_text as protocol
from launch import transfer_text


def exchange(session, selection=None):
    if selection is None:
        with protocol.text_selection(session) as local:
            exchange(session, local)
        return
    with protocol.text_selection(session) as second:
        for source, target, text in (
            (selection, second, "Linux → macOS\n".encode()),
            (second, selection, "macOS → Linux\n雪".encode()),
            (selection, second, b"q" * 65536),
        ):
            board = []

            def private_board(option, data=b""):
                board.append((option, data))
                return text

            transfer_text(source, b"P", private_board)
            transfer_text(target, b"Y", private_board)
            if board != [("--read", b""), ("--write", text)]:
                raise ValueError("Wayland text transfer mismatch")


def reject(function, *args):
    try:
        function(*args)
    except (OSError, ValueError):
        return
    raise ValueError("Invalid Wayland text input accepted")


def expect(peer, request):
    while request:
        chunk = peer.recv(len(request))
        if not chunk or not request.startswith(chunk):
            raise ValueError("Unexpected Wayland request")
        request = request[len(chunk):]


def serve(peer, incoming, outgoing):
    message, string = protocol._message, protocol._string
    seat = string(b"wl_seat")
    manager = string(b"ext_data_control_manager_v1")
    utf8, plain = map(string, protocol._MIMES)
    offer = 0xff000000
    peer.settimeout(5)
    expect(peer, message(1, 1, 2) + message(1, 0, 3))
    registry = (message(2, 0, 71, seat, 9) + message(2, 0, 72, string(b"zwlr_data_control_manager_v1"), 2) +
                message(2, 0, 73, manager, 1) + message(3, 0, 10) + message(1, 1, 3))
    peer.sendall(registry[:5])
    peer.sendall(registry[5:])
    expect(peer, message(2, 0, 71, seat, 1, 4) + message(2, 0, 73, manager, 1, 5) +
           message(5, 1, 6, 4) + message(1, 0, 7))
    peer.sendall(message(4, 0, 3) + message(6, 0, offer) + message(offer, 0, plain) +
                 message(offer, 0, utf8) + message(6, 1, offer) + message(7, 0, 11))
    expect(peer, message(1, 0, 8))
    peer.sendall(message(8, 0, 12))
    request = message(offer, 0, utf8)
    packet, fds, _, _ = socket.recv_fds(peer, len(request), 2)
    try:
        if len(fds) != 1 or not packet or not request.startswith(packet) or os.get_blocking(fds[0]):
            raise ValueError("Expected one nonblocking text pipe")
        expect(peer, request[len(packet):])
        protocol._pipe_identity(fds[0])
        os.write(fds[0], incoming)
    finally:
        for fd in fds:
            os.close(fd)
    expect(peer, message(1, 0, 9))
    peer.sendall(message(9, 0, 13))
    expect(peer, message(5, 0, 10) + message(10, 0, utf8) + message(10, 0, plain) +
           message(6, 0, 10) + message(1, 0, 11))
    reader, writer = os.pipe()
    try:
        try:
            send = message(10, 0, plain)
            socket.send_fds(peer, [send[:3]], [writer])
            peer.sendall(send[3:])
        finally:
            os.close(writer)
        result = bytearray()
        while select.select([reader], [], [], 5)[0]:
            chunk = os.read(reader, 8192)
            if not chunk:
                break
            result.extend(chunk)
        else:
            raise ValueError("Timed out waiting for offered text")
        if result != outgoing:
            raise ValueError("Wrong text from asynchronous Wayland source")
    finally:
        os.close(reader)
    peer.sendall(message(11, 0, 14))
    expect(peer, message(1, 0, 12))
    peer.sendall(message(10, 1) + message(6, 1, 0) + message(12, 0, 15))
    expect(peer, message(10, 1) + message(offer, 1))


def offline():
    reject(transfer_text, None, b"P", None)
    reject(transfer_text, object(), b"C", None)
    for invalid in (b"", b"\0", b"a\0b", b"\xff", b"x" * 65537, "abc", None):
        reject(protocol._text, invalid)
    for invalid in (b"", bytes(4), b"\x02\0\0\0abcd", b"\x03\0\0\0a\0\0\0"):
        reject(protocol._parse_string, invalid)
    reader, writer = os.pipe()
    try:
        reject(protocol._pipe_identity, reader)
    finally:
        os.close(reader)
        os.close(writer)
    display, peer = socket.socketpair()
    allocator, other = socket.socketpair()

    class Session:
        def wayland(self):
            return display, allocator

    with ThreadPoolExecutor(max_workers=1) as worker, display, allocator, peer, other:
        reject(protocol._pipe_identity, other.fileno())
        incoming, outgoing = "雪\n".encode(), b"x" * 65536
        server = worker.submit(serve, peer, incoming, outgoing)
        with protocol.text_selection(Session()) as selection:
            if selection.read() != incoming:
                raise ValueError("Wrong text from Wayland selection")
            selection.offer(outgoing)
            reject(selection.read)
            server.result()
        reject(selection.read)


if __name__ == "__main__":
    offline()
