import os
import socket
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import private_bus


QUERY = struct.pack("!6H", 1234, 256, 1, 0, 0, 0) + b"\x09localhost\0\0\x01\0\x01"


class NameChannel(unittest.TestCase):
    def request(self, *, network=True, desktop=True, kind=socket.SOCK_DGRAM, payload=QUERY, service=16,
                count=1, pid=None, leader=None):
        bus = private_bus.SessionBus(None, None, network=network)
        host, remote = socket.socketpair(type=socket.SOCK_DGRAM)
        client, reply = socket.socketpair(type=kind)
        self.addCleanup(client.close)
        client.settimeout(5)
        with host, remote, reply:
            reply.setblocking(False)
            header = struct.pack("<ii", os.getpid() if pid is None else pid, service)
            socket.send_fds(remote, [header, payload], [reply.fileno()] * count)
            self.assertTrue(bus.receive(host, os.getsid(0) if leader is None else leader, desktop=desktop))
        return client

    def test_localhost(self):
        answer = self.request().recv(512)
        identifier, flags, questions, answers, _, _ = struct.unpack_from("!6H", answer)
        self.assertEqual((identifier, flags & 0x800f, questions), (1234, 0x8000, 1))
        self.assertGreater(answers, 0)
        self.assertEqual(answer[12:len(QUERY)], QUERY[12:])
        self.assertIn(socket.inet_aton("127.0.0.1"), answer[len(QUERY):])

    def test_refusals(self):
        cases = (dict(network=False), dict(network=1), dict(desktop=None), dict(kind=socket.SOCK_STREAM),
                 dict(payload=b""), dict(payload=bytes(11)), dict(payload=bytes(1233)), dict(service=2),
                 dict(count=2), dict(pid=0), dict(leader=os.getsid(0) + 1))
        for options in cases:
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.request(**options)

    def test_named_endpoint(self):
        bus = private_bus.SessionBus(None, None, network=True)
        host, remote = socket.socketpair(type=socket.SOCK_DGRAM)
        with host, remote, tempfile.TemporaryDirectory(dir="/tmp") as directory:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as reply:
                reply.bind(os.path.join(directory, "named"))
                socket.send_fds(remote, [struct.pack("<ii", os.getpid(), 16), QUERY], [reply.fileno()])
                with self.assertRaises(ValueError):
                    bus.receive(host, os.getsid(0), desktop=True)

    def test_stalled_lookup(self):
        started = threading.Event()
        resume = threading.Event()
        stalled = threading.Event()
        slots = threading.BoundedSemaphore(1)

        def delay(query):
            started.set()
            if not resume.wait(5):
                stalled.set()
            return query

        with patch.object(private_bus, "_LOOKUPS", slots), patch.object(
                private_bus, "name_reply", side_effect=delay) as lookup:
            try:
                client = self.request()
                self.assertTrue(started.wait(5))
                client.close()
                self.request()
                self.assertFalse(stalled.is_set())
            finally:
                resume.set()
                self.assertTrue(slots.acquire(timeout=5))
                slots.release()
            lookup.assert_called_once_with(QUERY)


if __name__ == "__main__":
    unittest.main()
