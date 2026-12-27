import concurrent.futures
import os
import socket
import struct
import subprocess
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from private_bus import SessionBus


class DisplayBus(unittest.TestCase):
    def setUp(self):
        self.bus = SessionBus(None, None)
        self.addCleanup(self.bus.close_displays)

    def request(self, service, key=0, *, bus=None, pid=None, leader=None, desktop=True,
                count=1, kind=socket.SOCK_STREAM, abandon=False, tail=b""):
        host, remote = socket.socketpair(type=socket.SOCK_DGRAM)
        client, reply = socket.socketpair(type=kind)
        self.addCleanup(client.close)
        client.settimeout(3)
        with host, remote, reply:
            packet = struct.pack("<iii", os.getpid() if pid is None else pid, service, key) + tail
            self.assertEqual(socket.send_fds(remote, [packet], [reply.fileno()] * count), len(packet))
            if abandon:
                client.close()
            reply.close()
            self.assertTrue((bus or self.bus).receive(host, os.getsid(0) if leader is None else leader,
                                                      desktop=desktop))
        return client

    def bind(self, key=0, backlog=1, **kwargs):
        stream = self.request(32, key, **kwargs)
        self.assertEqual(stream.recv(1), b"B")
        if backlog is not None:
            stream.sendall(bytes([backlog]))
        return stream

    def stream(self, channel, expected=None, pid=None):
        tag, files, flags, _ = socket.recv_fds(channel, 1, 2)
        try:
            self.assertIn(tag, (b"E", b"X") if expected is None else (expected,))
            self.assertEqual((len(files), flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC)), (int(tag == b"X"), 0))
            if not files:
                return None
            peer = socket.socket(fileno=files[0])
            files.clear()
            self.addCleanup(peer.close)
            self.assertEqual((peer.family, peer.type), (socket.AF_UNIX, socket.SOCK_STREAM))
            self.assertFalse(peer.getsockname() or peer.getpeername())
            peer.settimeout(3)
            self.assertEqual(peer.recv(4), struct.pack("<i", pid or os.getpid()))
            return peer
        finally:
            for fd in files:
                os.close(fd)

    def test_connect(self):
        server = self.bind(31)
        with subprocess.Popen([sys.executable, "-ISB", "-c", "import sys; sys.stdin.read(1)"],
                              stdin=subprocess.PIPE) as child:
            reply = self.request(64, 31, pid=child.pid)
            client = self.stream(reply, b"X")
            client.sendall(b"request")
            accepted = self.stream(server, b"X", child.pid)
            self.assertEqual(accepted.recv(7), b"request")
            accepted.sendall(b"reply")
            self.assertEqual(client.recv(5), b"reply")
            accepted.close()
            self.assertEqual(client.recv(1), b"")

    def test_credits_and_rebind(self):
        server = self.bind(backlog=None)
        self.stream(self.request(64), b"E")
        server.sendall(b"\x02")
        self.stream(self.request(32), b"E")
        for _ in range(2):
            self.stream(self.request(64), b"X")
        self.stream(self.request(64), b"E")
        for _ in range(2):
            self.stream(server, b"X")
        server.sendall(b"AA")
        self.stream(self.request(64), b"X")
        self.stream(server, b"X")
        server.close()
        self.stream(self.request(64), b"E")
        self.bind()

    def test_ready(self):
        server = self.bind(2, backlog=None)
        pid = os.getpid()
        self.assertFalse(self.bus.display_ready(2, pid))
        server.sendall(b"\x01")
        self.assertFalse(self.bus.display_ready(2, pid + 1))
        self.assertFalse(self.bus.display_ready(18, pid))
        self.assertTrue(self.bus.display_ready(2, pid))
        self.stream(self.request(64, 2), b"X")
        self.assertFalse(self.bus.display_ready(2, pid))
        self.stream(server, b"X")
        server.sendall(b"A")
        self.assertTrue(self.bus.display_ready(2, pid))
        server.close()
        self.assertFalse(self.bus.display_ready(2, pid))

    def test_isolation(self):
        other = SessionBus(None, None)
        self.addCleanup(other.close_displays)
        server = self.bind()
        self.stream(self.request(64, bus=other), b"E")
        self.stream(self.request(64, 16), b"E")
        abstract = self.bind(16)
        second = self.bind(bus=other)
        self.bus.close_displays()
        self.assertEqual(server.recv(1), b"")
        self.assertEqual(abstract.recv(1), b"")
        self.stream(self.request(64, bus=other), b"X")
        self.stream(second, b"X")

    def test_concurrent_connect(self):
        server = self.bind(backlog=3)
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            replies = list(pool.map(self.request, [64] * 10))
        clients = [self.stream(reply) for reply in replies]
        self.assertEqual(clients.count(None), 7)
        for client in clients:
            if client:
                client.close()
        for _ in range(3):
            self.assertEqual(self.stream(server, b"X").recv(1), b"")

    def test_disconnected_and_invalid_streams(self):
        self.request(32, abandon=True)
        server = self.bind()
        self.request(64, abandon=True)
        self.stream(self.request(64), b"X")
        self.stream(server, b"X")
        server.sendall(b"AA")
        self.stream(self.request(64), b"E")
        self.assertEqual(server.recv(1), b"")
        for invalid in (0, 17, 65):
            server = self.bind(backlog=invalid)
            self.stream(self.request(64), b"E")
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
