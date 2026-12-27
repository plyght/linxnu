import hashlib
import struct
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
import vim_timeout
from plan import LinkedImage

PROGRAMS = [[1, 0, 0, 0, 0]]
TARGETS = {0x25aa80: "_lx_vim_start_timeout", 0x25a9cc: "_lx_vim_stop_timeout", 0x25ac24: "_lx_vim_delete_timer"}


def fixture(linux=True):
    image = LinkedImage.__new__(LinkedImage)
    image.linux = linux
    image.name = "img2"
    image.data = "_so2_data"
    image.image = bytearray(0x25ac28)
    image.rx = (0, 0, 0, 0, 0, len(image.image))
    image.labels = {}
    image.adapt = []
    image.refs = {0x25a9c8: (4, image.page(4, image.data, 0x5f000)),
                  0x25ac20: (4, image.page(1, image.data, 0x5f000))}
    names = b"\0start_timeout\0stop_timeout\0delete_timer\0"
    image.image[:len(names)] = names
    for i, (name, entry) in enumerate(((b"start_timeout", 0x25aa80), (b"stop_timeout", 0x25a9c8),
                                       (b"delete_timer", 0x25ac20))):
        struct.pack_into("<IBBHQQ", image.image, 64 + i * 24, names.index(name), 18, 0, 12, entry, 0)
    struct.pack_into("<QQqQQq", image.image, 160, 0x4ea3d8, 1027, 0x25a9c8, 0x4ee890, 1027, 0x25aa80)
    image.sections = {".dynstr": (0, 0, 0, 0, 0, len(names)), ".dynsym": (0, 0, 0, 0, 64, 72),
                      ".rela.dyn": (0, 0, 0, 0, 160, 48)}
    struct.pack_into("<I", image.image, 0x25aa80, 0xd10243ff)
    struct.pack_into("<II", image.image, 0x25a9c8, 0xb0001684, 0x9113c080)
    struct.pack_into("<II", image.image, 0x25ac20, 0xb0001681, 0x9113c021)
    image.elf = SimpleNamespace(name="vim", data=bytes(image.image))
    return image


class VimAdapter(unittest.TestCase):
    def setUp(self):
        self.image = fixture()
        digest = hashlib.sha256(self.image.elf.data).hexdigest()
        replacement = patch.object(vim_timeout, "DIGEST", digest)
        replacement.start()
        self.addCleanup(replacement.stop)

    def test_branches(self):
        for image in (self.image, fixture(False)):
            original = image.refs.copy()
            self.assertTrue(vim_timeout.prepare([image], PROGRAMS))
            self.assertEqual(image.refs.keys() - original.keys(), TARGETS.keys())
            for pc, ref in original.items():
                self.assertEqual(image.refs[pc], ref)
            for pc, target in TARGETS.items():
                site = f"Lsite_img2_{pc}"
                self.assertEqual(image.refs[pc], (4, "b " + site))
                start = image.adapt.index(site + ":") + 1
                self.assertEqual(image.adapt[start:start + 3], [image.page(16, target),
                                 "add x16,x16," + image.low(target), "br x16"])
            self.assertFalse(vim_timeout.prepare([image], PROGRAMS))

    def test_selection(self):
        other = SimpleNamespace(elf=SimpleNamespace(name="other"))
        self.assertFalse(vim_timeout.prepare([other], PROGRAMS))
        self.assertFalse(vim_timeout.prepare([self.image, self.image], PROGRAMS))
        self.assertFalse(vim_timeout.prepare([other, self.image], [[2, 0, 0, 0, 0, 1]]))
        self.image.elf.data += b"x"
        self.assertFalse(vim_timeout.prepare([self.image], PROGRAMS))
        self.assertFalse(self.image.adapt)

    def test_unchanged_on_mismatch(self):
        for offset in (64 + 8, 160 + 8, 160 + 40, 0x25a9c8, 0x25ac20, *TARGETS):
            with self.subTest(offset=hex(offset)):
                self.image.image[offset] ^= 1
                self.check_unchanged()
                self.image.image[offset] ^= 1
        self.image.refs[0x25ac24] = (4, "br x9")
        self.check_unchanged()
        del self.image.refs[0x25ac24]
        del self.image.refs[0x25ac20]
        self.check_unchanged()

    def check_unchanged(self):
        original = self.image.refs.copy()
        self.assertFalse(vim_timeout.prepare([self.image], PROGRAMS))
        self.assertEqual(self.image.refs, original)
        self.assertFalse(self.image.labels)
        self.assertFalse(self.image.adapt)


if __name__ == "__main__":
    unittest.main()
