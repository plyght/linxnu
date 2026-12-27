import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
import usr_files
from aurora import layout
from usr_files import measure


class LayoutTests(unittest.TestCase):
    def test_mounts(self):
        root = b"1 2 0:40 /root / rw shared:1 - btrfs /dev/nvme0n1p4 rw\n"
        home = b"3 1 0:41 /home /home rw - btrfs /dev/nvme0n1p4 rw\n"
        arch = root.replace(b"/root", b"/@")
        sibling = home.replace(b"/home", b"/@home", 1)
        self.assertTrue(layout(root + home)[0])
        self.assertTrue(layout(arch + sibling)[0])
        self.assertTrue(layout(b"1 2 0:1 / / rw - ext4 /dev/nvme0n1p4 rw\n")[0])
        for data in (home, root[:-1], root + root, root + home.replace(b"p4", b"p5"),
                     root + sibling, arch + home, arch + sibling.replace(b"p4", b"p5"), arch + sibling + home,
                     arch + sibling.replace(b"/@home", b"/@"), arch + sibling.replace(b"/@home", b"/@/home"),
                     root + home.replace(b"/home", b"/usr"), root.replace(b"btrfs", b"other"),
                     root.replace(b"nvme0n1p4", b"mapper/private"), root.replace(b"nvme0n1p4", b"dm-0")):
            matched, message = layout(data)
            self.assertFalse(matched)
            self.assertNotIn("private", message)
            self.assertNotIn("/dev/", message)


@unittest.skipUnless(sys.platform == "linux", "Linux package reader")
class PackageFiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.fd = os.open(self.root, os.O_PATH | os.O_DIRECTORY)
        self.addCleanup(os.close, self.fd)
        self.alias = Path("usr/lib/libinput.so.10")
        self.member = self.alias.with_name("libinput.so.10.13.0")
        (self.root / self.member.parent).mkdir(parents=True)
        self.data = b"input library"
        (self.root / self.member).write_bytes(self.data)
        self.expected = len(self.data), hashlib.sha256(self.data).hexdigest(), self.member

    def test_library(self):
        self.assertIsNone(measure(self.fd, self.alias))
        self.assertEqual(measure(self.fd, self.member), self.expected)
        link = self.root / self.alias
        link.symlink_to(self.member.name)
        self.assertEqual(measure(self.fd, self.alias, {self.member}), self.expected)
        with self.assertRaises(ValueError):
            measure(self.fd, self.alias)
        for target in (str(self.root / self.member), "./" + self.member.name, "other"):
            link.unlink()
            link.symlink_to(target)
            with self.assertRaises(ValueError):
                measure(self.fd, self.alias, (self.member,))
        link.unlink()
        link.symlink_to(self.member.name)
        (self.root / self.member).unlink()
        (self.root / self.member).symlink_to(self.alias.name)
        with self.assertRaises(ValueError):
            measure(self.fd, self.alias, (self.member, self.alias))

    def test_keyboard_link(self):
        source = Path("usr/share/X11/xkb")
        path = source / "rules/evdev"
        target = Path("usr/share/xkeyboard-config-2/rules/evdev")
        (self.root / target.parent).mkdir(parents=True)
        (self.root / target).write_bytes(self.data)
        link = self.root / source
        link.parent.mkdir()
        link.symlink_to("/usr/share/xkeyboard-config-2")
        self.assertEqual(measure(self.fd, path, [target]), (*self.expected[:2], target))
        with self.assertRaises(ValueError):
            measure(self.fd, path)
        link.unlink()
        link.symlink_to("../xkeyboard-config-2")
        with self.assertRaises(ValueError):
            measure(self.fd, path, [target])

    def test_rejections(self):
        (self.root / "usr/bin").symlink_to("lib")
        os.mkfifo(self.root / self.alias)
        for name in ("/usr/lib/file", "etc/shadow", "usr/bin/../lib/file", "usr/bin/bash", "usr/lib", self.alias):
            with self.assertRaises(ValueError):
                measure(self.fd, Path(name))
        with (self.root / self.member).open("wb") as file:
            file.truncate(usr_files.LIMIT + 1)
        with self.assertRaises(ValueError):
            measure(self.fd, self.member)

    def test_replaced_file(self):
        original = usr_files.digest

        def replace(fd, size):
            result = original(fd, size)
            (self.root / self.alias).write_bytes(self.data)
            (self.root / self.alias).replace(self.root / self.member)
            return result

        with patch.object(usr_files, "digest", replace), self.assertRaises(ValueError):
            measure(self.fd, self.member)


if __name__ == "__main__":
    unittest.main()
