import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from roots import BLOCK, LEAF, chunks, inline_programs, install_image, metadata
from session import root_image

SCRIPT = Path("usr/bin/bashbug")
LIBRARY = Path("usr/lib/libsmall.so")
SHELL = b"#!/bin/sh\n" + b"echo ok\n" * 895
ELF = b"\x7fELF" + bytes(range(256)) * 27


def leaf(data, pos=4066, size=1377):
    image = bytearray(LEAF)
    item = struct.pack("<QQ5x", 6, len(data)) + data
    first = LEAF - len(item)
    struct.pack_into("<Q", image, 48, 0)
    struct.pack_into("<QQIB", image, 80, 6, 256, 1, 0)
    struct.pack_into("<QBQII", image, 101, 343, 108, 0, first - 101, len(item))
    image[first:] = item
    image[pos - 21:pos + size] = item[:21 + size]
    return image


class InlinePrograms(unittest.TestCase):
    def test_active_image(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "root.img"
            source = path.with_suffix(".new")
            with source.open("xb") as file:
                file.truncate(1 << 20)
            install_image(source, path)
            original = path.stat().st_ino
            source.write_bytes(b"replacement")
            with root_image(path):
                with self.assertRaises(BlockingIOError):
                    install_image(source, path)
                self.assertEqual(original, path.stat().st_ino)
                self.assertEqual(source.read_bytes(), b"replacement")
            install_image(source, path)
            self.assertEqual(path.read_bytes(), b"replacement")
            link = path.with_suffix(".link")
            link.symlink_to(path)
            source.write_bytes(b"another")
            with self.assertRaises(OSError):
                install_image(source, link)
            self.assertTrue(link.is_symlink())
            self.assertEqual(path.read_bytes(), b"replacement")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "volume.img"

    def recipes(self, image, files):
        self.path.write_bytes(image)
        return json.loads(json.dumps(inline_programs(self.path, files)))

    def test_split_prefix(self):
        for name, data, pos in ((SCRIPT, SHELL, 4066), (LIBRARY, ELF, BLOCK + 2)):
            with self.subTest(name=name):
                files = {name: (None, data)}
                image = leaf(data, pos)
                entries = self.recipes(image, files)
                self.assertEqual(entries[0][:2], [str(name), 1377])
                self.assertEqual(len(entries[1]), 3)
                self.assertNotIn(data[:64].hex(), json.dumps(entries))
                blocks = set(chunks(files, entries))
                for offset in range(0, LEAF, BLOCK):
                    self.assertIn(bytes(image[offset:offset + BLOCK]), blocks)

    def test_shared_block(self):
        data = SHELL[:512]
        files = {SCRIPT: (None, data)}
        image = leaf(data, LEAF - 1100, 100)
        entries = self.recipes(image, files)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][:2], [str(SCRIPT), 100])
        self.assertEqual(entries[0][3], str(SCRIPT))
        self.assertIn(bytes(image[-BLOCK:]), chunks(files, entries))

    def test_legacy(self):
        files = {SCRIPT: (None, SHELL[:512]), LIBRARY: (None, ELF[:512])}
        image = b"abc" + SHELL[:512] + b"def" + ELF[:512]
        suffix = bytes(BLOCK - len(image))
        legacy = [[str(SCRIPT), b"abc".hex(), str(LIBRARY), b"def".hex(), suffix.hex()]]
        self.assertEqual(self.recipes(image + suffix, files), legacy)
        self.assertIn(image + suffix, chunks(files, legacy))

    def test_mirrored_prefix(self):
        files = {SCRIPT: (None, SHELL)}
        node = leaf(SHELL)
        struct.pack_into("<Q", node, 48, LEAF)
        image = node + bytes(LEAF) + node
        entries = self.recipes(image, files)
        self.assertIn(bytes(node[:BLOCK]), chunks(files, entries))
        image[-1] ^= 1
        entries = self.recipes(image, files)
        self.assertNotIn(bytes(node[:BLOCK]), chunks(files, entries))

    def test_invalid_lengths(self):
        files = {SCRIPT: (None, SHELL)}
        entry = self.recipes(leaf(SHELL), files)[0]
        for length in (None, True, 0, -1, 63, len(SHELL), len(SHELL) + 1, "1377", 1377.0, []):
            with self.subTest(length=length), self.assertRaises(ValueError):
                list(chunks(files, [[entry[0], length, *entry[2:]]]))
        with self.assertRaises(ValueError):
            list(chunks(files, [entry, entry]))

    def test_unrecognized_prefix(self):
        files = {SCRIPT: (None, SHELL)}
        for pos in (48, 96, 100, 118, 4066 - 21, 4066 - 13, 4066 - 1, 4066 + 20, LEAF - 1):
            image = leaf(SHELL)
            image[pos] ^= 1
            with self.subTest(pos=pos):
                entries = self.recipes(image, files)
                self.assertNotIn(bytes(image[:BLOCK]), chunks(files, entries))
                self.assertFalse(metadata(image[:BLOCK]))

    def test_unexpected_literals(self):
        files = {SCRIPT: (None, SHELL)}
        for literal in (b"#!/bin/other", b"\x7fELF"):
            image = leaf(SHELL)
            image[6000:6000 + len(literal)] = literal
            entries = self.recipes(image, files)
            with self.subTest(literal=literal), self.assertRaisesRegex(ValueError, "invalid inline metadata"):
                list(chunks(files, entries))


if __name__ == "__main__":
    unittest.main()
