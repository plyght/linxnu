import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from wayland_export import file_path


class ExportPaths(unittest.TestCase):
    def test_one_local_file(self):
        for ending in (b"", b"\n", b"\r\n"):
            with self.subTest(ending=ending):
                path = file_path(b"file:///home/linxnu/Docs/My%20caf%C3%A9%20%23%25.txt" + ending, b"/home/linxnu")
                self.assertEqual(path, "/home/linxnu/Docs/My café #%.txt".encode())

    def test_ambiguous_or_private_paths(self):
        base = b"file:///home/linxnu/"
        for name in (
            b"", b"/", b".", b"..", b"a//b", b"./a", b"%2e%2e/private", b".private", b"a/%2Eprivate",
            b"file/", b"text%00", b"text%0a", b"text%0D", b"text%7F", b"file%2fchild", b"text%5cchild",
            b"text%3Achild", b"file?#", b"text?query", b"text#fragment", b"%", b"%0x", b"%ff", b"a%EF%BB%BFb",
            b"line%E2%80%A8break", b"trick%E2%80%AEtxt", b"file\r", b"file\n\n", b"a\n" + base + b"b",
            b"a\r\n" + base + b"a", b"a" * 256, b"dir/" * 32 + b"name", (b"a" * 255 + b"/") * 16 + b"b",
            b"%61" * 5500,
        ):
            with self.subTest(length=len(name)), self.assertRaises(ValueError):
                file_path(base + name, b"/home/linxnu")

    def test_foreign_uris(self):
        for uri in (
            b"", b"file:///home/linxnu", b"file:///home/linxnu2/f", b"file:///home/other/f",
            b"file:///etc/passwd", b"file://host/home/linxnu/f", b"file:////home/linxnu/f",
            b"file:/home/linxnu/f", b"https:///home/linxnu/f", b"/home/linxnu/f",
        ):
            with self.subTest(uri=uri), self.assertRaises(ValueError):
                file_path(uri, b"/home/linxnu")

    def test_invalid_home(self):
        for home in (b"/", b"/home", b"/root", b"/home/", b"/home/..", b"/home/me/child", b"/home/name/"):
            with self.subTest(home=home), self.assertRaises(ValueError):
                file_path(b"file://" + home + b"/note", home)


if __name__ == "__main__":
    unittest.main()
