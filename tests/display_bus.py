import concurrent.futures
import os
import select
import shlex
import socket
import struct
import subprocess
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from applications import document_command, document_handlers
from private_bus import SessionBus


class DisplayBus(unittest.TestCase):
    def setUp(self):
        self.bus = SessionBus(None, None)
        self.pending = {}
        self.addCleanup(self.bus.close_displays)

    def request(self, service, key=0, *, bus=None, pid=None, leader=None, desktop=True,
                count=1, kind=socket.SOCK_STREAM, abandon=False, tail=b""):
        host, remote = socket.socketpair(type=socket.SOCK_DGRAM)
        client, reply = socket.socketpair(type=kind)
        self.addCleanup(client.close)
        self.addCleanup(reply.close)
        client.settimeout(3)
        with host, remote:
            packet = struct.pack("<iii", os.getpid() if pid is None else pid, service, key) + tail
            self.assertEqual(socket.send_fds(remote, [packet], [reply.fileno()] * count), len(packet))
            if abandon:
                client.close()
            self.assertTrue((bus or self.bus).receive(host, os.getsid(0) if leader is None else leader,
                                                      desktop=desktop))
            if not abandon:
                self.pending[client] = reply
            else:
                reply.close()
        return client

    def test_document(self):
        desktop = object()
        name = "/home/user/May's notes $1 (1).txt"
        path = name.encode()
        entries = {name: b"exec /usr/bin/" + name.encode("ascii")
                   for name in ("nautilus", "pcmanfm", "l3afpad", "gnome-text-editor")}
        handlers = {b"L": "l3afpad", b"G": "gnome-text-editor"}
        self.assertEqual(document_handlers(entries, ()), handlers)
        self.assertEqual(document_handlers(entries, ("gnome-text-editor",)), {b"L": "l3afpad"})
        self.assertFalse(document_handlers(entries, ("nautilus", "pcmanfm")))
        self.assertFalse(document_handlers({"nautilus": entries["nautilus"], "l3afpad": b"false"}, ()))
        self.assertIsNone(document_command(path, "bash"))
        for editor in handlers.values():
            self.assertEqual(shlex.split(document_command(path, editor).decode()), ["exec", "/usr/bin/" + editor, name])
            for invalid in (b"", b".", b"/", b"notes.txt", b"/a/../b", b"/a//b", b"/bad\0x", b"/a\nb",
                            b"/\xff", b"/" + b"x" * 1232):
                self.assertIsNone(document_command(invalid, editor))
        with self.bus.documents(desktop) as documents:
            documents.settimeout(1)
            for packet in (b"L" + path, b"G" + path, b"G/" + b"n" * 1231):
                key, = struct.unpack("<i", packet[:4])
                self.request(256, key, tail=packet[4:], desktop=object())
                self.assertFalse(select.select([documents], [], [], 0)[0])
                stream = self.request(256, key, tail=packet[4:], desktop=desktop)
                data, fds, flags, _ = socket.recv_fds(documents, 1233, 1)
                self.assertEqual(len(fds), 1)
                with socket.socket(fileno=fds[0]) as peer:
                    self.assertFalse(flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC))
                    self.assertEqual(data, packet)
                    peer.sendall(b"O")
                    self.assertEqual(stream.recv(1), b"O")
            for packet in (b"X" + path, b"Lbad", b"G/" + b"n" * 1232):
                with self.assertRaises(ValueError):
                    self.request(256, struct.unpack("<i", packet[:4])[0], tail=packet[4:], desktop=desktop)
            with self.assertRaises(ValueError):
                self.request(256, key, tail=path[4:], desktop=None)
        self.assertIsNone(self.bus.document_target)

    def bind(self, key=0, backlog=1, **kwargs):
        stream = self.request(32, key, **kwargs)
        self.assertEqual(stream.recv(1), b"B")
        self.pending.pop(stream).close()
        if backlog is not None:
            stream.sendall(bytes([backlog]))
        return stream

    def client(self, channel, expected=None):
        tag, files, flags, _ = socket.recv_fds(channel, 1, 2)
        for fd in files:
            os.close(fd)
        self.assertIn(tag, (b"E", b"X") if expected is None else (expected,))
        self.assertFalse(files or flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC))
        self.pending.pop(channel).close()
        if tag == b"E":
            return None
        self.assertEqual(channel.recv(4), struct.pack("<i", os.getpid()))
        return channel

    def accept(self, channel, pid=None):
        tag, files, flags, _ = socket.recv_fds(channel, 1, 2)
        try:
            self.assertEqual(tag, b"X")
            self.assertEqual((len(files), flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC)), (1, 0))
            self.assertEqual(channel.recv(4), struct.pack("<i", pid or os.getpid()))
            peer = socket.socket(fileno=files[0])
            files.clear()
            self.addCleanup(peer.close)
            self.assertEqual((peer.family, peer.type), (socket.AF_UNIX, socket.SOCK_STREAM))
            self.assertFalse(peer.getsockname())
            peer.settimeout(3)
            peer.sendall(struct.pack("<ci", b"X", os.getpid()))
            return peer
        finally:
            for fd in files:
                os.close(fd)

    def test_connect(self):
        server = self.bind(31)
        with subprocess.Popen([sys.executable, "-ISB", "-c", "import sys; sys.stdin.read(1)"],
                              stdin=subprocess.PIPE) as child:
            reply = self.request(64, 31, pid=child.pid)
            self.assertFalse(select.select([reply], [], [], 0)[0])
            accepted = self.accept(server, child.pid)
            client = self.client(reply, b"X")
            self.assertFalse(client.getpeername())
            client.sendall(b"request")
            self.assertFalse(accepted.getpeername())
            self.assertEqual(accepted.recv(7), b"request")
            accepted.sendall(b"reply")
            self.assertEqual(client.recv(5), b"reply")
            accepted.close()
            self.assertEqual(client.recv(1), b"")

    def test_credits_and_rebind(self):
        server = self.bind(backlog=None)
        self.client(self.request(64), b"E")
        server.sendall(b"\x02")
        self.client(self.request(32), b"E")
        pending = [self.request(64) for _ in range(2)]
        self.client(self.request(64), b"E")
        for client in pending:
            self.accept(server)
            self.client(client, b"X")
        server.sendall(b"AA")
        client = self.request(64)
        self.accept(server)
        self.client(client, b"X")
        server.close()
        self.client(self.request(64), b"E")
        self.bind()

    def test_ready(self):
        server = self.bind(2, backlog=None)
        pid = os.getpid()
        self.assertFalse(self.bus.display_ready(2, pid))
        server.sendall(b"\x01")
        self.assertFalse(self.bus.display_ready(2, pid + 1))
        self.assertFalse(self.bus.display_ready(18, pid))
        self.assertTrue(self.bus.display_ready(2, pid))
        client = self.request(64, 2)
        self.assertFalse(self.bus.display_ready(2, pid))
        self.accept(server)
        self.client(client, b"X")
        server.sendall(b"A")
        self.assertTrue(self.bus.display_ready(2, pid))
        server.close()
        self.assertFalse(self.bus.display_ready(2, pid))

    def test_isolation(self):
        other = SessionBus(None, None)
        self.addCleanup(other.close_displays)
        server = self.bind()
        self.client(self.request(64, bus=other), b"E")
        self.client(self.request(64, 16), b"E")
        abstract = self.bind(16)
        second = self.bind(bus=other)
        self.bus.close_displays()
        self.assertEqual(server.recv(1), b"")
        self.assertEqual(abstract.recv(1), b"")
        client = self.request(64, bus=other)
        self.accept(second)
        self.client(client, b"X")

    def test_concurrent_connect(self):
        server = self.bind(backlog=3)
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            replies = list(pool.map(self.request, [64] * 10))
        accepted = [self.accept(server) for _ in range(3)]
        clients = [self.client(reply) for reply in replies]
        self.assertEqual(clients.count(None), 7)
        for client in clients:
            if client:
                client.close()
        for peer in accepted:
            self.assertEqual(peer.recv(1), b"")

    def test_disconnected_and_invalid_streams(self):
        self.request(32, abandon=True)
        server = self.bind()
        self.request(64, abandon=True)
        client = self.request(64)
        self.accept(server)
        self.client(client, b"X")
        server.sendall(b"AA")
        self.client(self.request(64), b"E")
        self.assertEqual(server.recv(1), b"")
        for invalid in (0, 17, 65):
            server = self.bind(backlog=invalid)
            self.client(self.request(64), b"E")
            self.assertEqual(server.recv(1), b"")

    def test_invalid_requests(self):
        cases = (dict(desktop=None), dict(key=-1), dict(key=32), dict(count=0), dict(count=2),
                 dict(kind=socket.SOCK_DGRAM), dict(pid=0), dict(leader=os.getsid(0) + 1), dict(tail=b"0"))
        for service in (32, 64):
            for options in cases:
                with self.subTest(service=service, options=options), self.assertRaises(ValueError):
                    self.request(service, **options)


def native(binary):
    bus = SessionBus(None, None, identity=(1100, 1101))
    host, remote = socket.socketpair(type=socket.SOCK_DGRAM)
    with host, remote, concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        fd = remote.fileno()
        with subprocess.Popen([binary, str(fd)], pass_fds=(fd,), start_new_session=True) as process:
            remote.close()
            stop = threading.Event()
            relay = pool.submit(bus.forward, host, process, stop, True)
            try:
                status = process.wait(timeout=30)
            finally:
                stop.set()
                if process.poll() is None:
                    process.kill()
                bus.close_displays()
            relay.result(timeout=5)
            if status:
                raise RuntimeError(f"Native display client exited with status {status}")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--native":
        native(sys.argv[2])
    else:
        unittest.main()
