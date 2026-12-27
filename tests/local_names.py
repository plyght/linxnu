import socket
import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from name_reply import name_reply


def query(name=b"\x05Linux\x04test\0", kind=1, group=1, flags=256, counts=(1, 0, 0, 0)):
    return struct.pack("!6H", 154, flags, *counts) + name + struct.pack("!HH", kind, group)


def address(host):
    ipv6 = ":" in host
    return (socket.AF_INET6 if ipv6 else socket.AF_INET, socket.SOCK_STREAM, 6, "",
            (host, 0, 0, 0) if ipv6 else (host, 0))


class Lookup(unittest.TestCase):
    def test_localhost(self):
        packet = query(b"\x09localhost\0")
        reply = name_reply(packet)
        self.assertEqual(reply[:len(packet)], struct.pack("!6H", 154, 0x8180, 1, 1, 0, 0) + packet[12:])
        self.assertEqual(reply[len(packet):], bytes.fromhex("c00c000100010000000000047f000001"))

    @patch("socket.getaddrinfo")
    def test_ipv6(self, lookup):
        lookup.return_value = [address("::1")] * 2 + [address("::2"), address("127.0.0.1")]
        opt = struct.pack("!BHHIH", 0, 41, 1232, 0x8000, 0)
        request = query(kind=28, flags=32, counts=(1, 0, 0, 1))
        reply = name_reply(request + opt)
        lookup.assert_called_once_with("Linux.test", None, socket.AF_INET6, socket.SOCK_STREAM)
        record = bytes.fromhex("c00c001c0001000000000010")
        expected = struct.pack("!6H", 154, 0x8080, 1, 2, 0, 1) + request[12:]
        expected += b"".join(record + i.to_bytes(16, "big") for i in (1, 2))
        self.assertEqual(reply, expected + struct.pack("!BHHIH", 0, 41, 512, 0x8000, 0))

    @patch("socket.getaddrinfo")
    def test_limits(self, lookup):
        lookup.return_value = [address(f"192.0.2.{i}") for i in range(100)]
        packet = query((b"\x3f" + b"a" * 63) * 3 + b"\x3d" + b"a" * 61 + b"\0")
        reply = name_reply(packet)
        count = (512 - len(packet)) // 16
        self.assertEqual(len(reply), len(packet) + count * 16)
        self.assertEqual(struct.unpack_from("!6H", reply), (154, 0x8180, 1, count, 0, 0))

    @patch("socket.getaddrinfo")
    def test_failures(self, lookup):
        unknown = socket.gaierror(socket.EAI_NONAME, "unknown")
        for failure, status in (([unknown, [address("::1")]], 0), (unknown, 3),
                                (socket.gaierror(socket.EAI_AGAIN, "again"), 2), (OSError(), 2)):
            lookup.side_effect = failure
            self.assertEqual(name_reply(query()), struct.pack("!6H", 154, 0x8180 | status, 1, 0, 0, 0) + query()[12:])

    @patch("socket.getaddrinfo")
    def test_invalid(self, lookup):
        for data in (b"", query()[:11], query(flags=0x8000), bytes(1233)):
            self.assertIsNone(name_reply(data))
        long_name = (b"\x3f" + b"a" * 63) * 4 + b"\0"
        for packet in (query()[:-1], query(b"\xc0\x0c"), query(b"\0"), query(long_name), query(b"\x02a-\0"),
                       query(b"\x01\xff\0"), query(b"\x03127\x011\0"), query(b"\x0a0x7f000001\0"), query(b"\x03a.b\0"),
                       query(flags=0x100 | 0x40), query(counts=(2, 0, 0, 0)), query(counts=(1, 1, 0, 0)),
                       query(counts=(1, 0, 0, 1)) + b"\0" * 11, query() + b"\0"):
            self.assertEqual(name_reply(packet), struct.pack("!6H", 154, 0x8181, 0, 0, 0, 0))
        for packet in (query(kind=255), query(group=3)):
            self.assertEqual(name_reply(packet), struct.pack("!6H", 154, 0x8185, 1, 0, 0, 0) + packet[12:])
        self.assertEqual(name_reply(query(flags=0x0800)), struct.pack("!6H", 154, 0x8884, 0, 0, 0, 0))
        lookup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
