import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
import assets


class AssetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as folder:
            cls.files = assets.resources(Path(folder), True)
        cls.data = assets.archive(cls.files)
        cls.keymap = assets.regular(assets.KEYMAP, 71416, assets.MAP_DIGEST)

    def test_archive(self):
        self.assertEqual(len(self.files), 37)
        self.assertEqual(assets.archive(dict(reversed(list(self.files.items())))), self.data)
        for path in ("", ".", "../escape", "/absolute", "dir//file", "dir/./file", "dir/../file", "nul\0"):
            with self.assertRaisesRegex(ValueError, "invalid resource path"):
                assets.archive({path: b"x"})
        with self.assertRaisesRegex(ValueError, "file as parent"):
            assets.archive({"a": b"a", "a/b": b"b"})
        for data in (b"", bytes((1 << 20) + 1)):
            with self.assertRaisesRegex(ValueError, "invalid resource"):
                assets.archive({"font": data})
        fonts = self.files.copy()
        fonts["usr/share/fonts/TTF/DejaVuSans.ttf"] = fonts["usr/share/fonts/TTF/DejaVuSansMono.ttf"]
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            assets.archive(fonts)

    def test_assembly(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        work = Path(folder.name)
        os.chdir(work)
        assets.ROOT.mkdir()
        target = assets.ROOT / "assets.s"
        for keymap in (self.keymap[:-1], b"!" + self.keymap[1:]):
            assets.KEYMAP.write_bytes(keymap)
            with self.assertRaises(ValueError):
                assets.assemble(work, self.data, target, True)
            self.assertFalse(target.exists())
            self.assertFalse(assets.ARCHIVE.exists())
        assets.KEYMAP.unlink()
        original = work / "original"
        original.write_bytes(self.keymap)
        assets.KEYMAP.symlink_to(original)
        with self.assertRaises(ValueError):
            assets.assemble(work, self.data, target, True)
        assets.KEYMAP.unlink()
        assets.KEYMAP.write_bytes(self.keymap)
        target.symlink_to(original)
        for linux in (False, True):
            assets.assemble(work, self.data, target, linux)
            expected = target.read_bytes()
            self.assertEqual(original.read_bytes(), self.keymap)
            self.assertTrue(expected.startswith(b".section .rodata\n" if linux else b".section __TEXT,__const\n"))
            self.assertEqual(assets.ARCHIVE.read_bytes(), self.data)
            assets.assemble(work, self.data, target, linux)
            self.assertEqual(target.read_bytes(), expected)
        assets.CACHE.symlink_to(work)
        with self.assertRaisesRegex(ValueError, "redirected package cache"):
            assets.build(["--offline", str(target)])


if __name__ == "__main__":
    unittest.main()
