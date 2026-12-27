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


@unittest.skipUnless(sys.platform == "linux", "Linux mount table reader")
class SplitLayoutTests(unittest.TestCase):
    device = b"UUID=12345678-abcd-1234-abcd-123456789012"
    root = b"1 2 0:40 /root / rw shared:1 - btrfs /dev/nvme0n1p4 rw,ssd,subvolid=256,subvol=/root\n"
    home = b"3 1 0:41 /home /home rw - btrfs /dev/nvme0n1p4 rw,ssd,subvolid=257,subvol=/home\n"
    arch = root.replace(b"/root", b"/@") + home.replace(b" /home /home ", b" /@home /home ").replace(
        b"subvol=/home", b"subvol=/@home")
    system = device + b" / btrfs subvol=root,compress=zstd:1 0 0\n"
    user = device + b" /home btrfs compress=zstd:1,subvol=/home 0 0\n"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.table = Path(folder.name, "etc/fstab")
        self.table.parent.mkdir()
        self.fd = os.open(folder.name, os.O_PATH | os.O_DIRECTORY)
        self.addCleanup(os.close, self.fd)

    def check(self, accepted, data=None, mounts=None):
        if data is not None:
            self.table.write_bytes(data)
        matched, message = layout(mounts or self.root + self.home, self.fd)
        self.assertEqual(matched, accepted)
        for private in ("12345678", "nvme0n1p4", "subvolid", "private"):
            self.assertNotIn(private, message)
        if data is not None:
            self.assertEqual(self.table.read_bytes(), data)

    def test_aurora(self):
        table = self.system + self.user
        self.check(True, table)
        self.check(True, b"# first boot\n" + self.user + self.system.replace(b" ", b"\t") +
                   b"UUID=boot /boot ext4 defaults 0 2\nUUID=efid /boot/efi vfat umask=0077 0 2\n")
        for invalid in (self.system, self.user, table + self.user, table.replace(self.device, self.device.upper()),
                        table.replace(b"1234", b"4321", 1), table.replace(b"subvol=root", b"subvol=home"),
                        table.replace(b"subvol=/home", b"subvol=//home"), table.replace(b",compress=zstd:1", b""),
                        table.replace(b"zstd:1", b"zstd:3"), table.replace(b"subvol=", b"rw,subvol="),
                        table + self.device + b" /boot ext4 defaults 0 2\n", table + b"/private none swap sw 0 0\n",
                        table + b"UUID=private /home/private ext4 defaults 0 2\n", table + b"\0",
                        table + b"#" * 16384):
            self.check(False, invalid)
        self.check(False, table, self.root + self.home.replace(b"257", b"256"))
        self.check(False, table, self.root + self.home.replace(b"subvol=/home", b"subvol=/@home"))

    def test_arch(self):
        simple = self.device + b" / btrfs subvol=/@ 0 0\n" + self.device + b" /home btrfs subvol=@home 0 0\n"
        self.check(True, simple, self.arch)
        self.check(True, simple.replace(b"subvol=", b"compress=zstd:1,subvol="), self.arch)
        table = (self.device + b" / btrfs rw,relatime,ssd,discard=async,compress=zstd,subvolid=256,subvol=/@ 0 0\n" +
                 self.device + b" /home btrfs space_cache=v2,rw,noatime,subvol=/@home,compress=zstd:3,"
                 b"subvolid=257 0 0\n")
        self.check(True, table, self.arch)
        self.check(True, table.replace(b"subvolid=256,", b"").replace(b",subvolid=257", b""), self.arch)
        for invalid in (table.replace(b"subvolid=256", b"subvolid=1256"),
                        table.replace(b"subvolid=257", b"subvolid=0257"), table.replace(b"ssd", b"ssd,ssd"),
                        table.replace(b"rw,", b""), table.replace(b"relatime", b"noatime,relatime"),
                        table.replace(b"discard=async", b"discard"), table.replace(b"zstd:3", b"zstd:1"),
                        simple.replace(b"subvol=", b"rw,subvol=", 1), simple.replace(b"subvol=", b"ro,subvol=")):
            self.check(False, invalid, self.arch)
        self.check(False, table, self.arch.replace(b"subvolid=257,", b""))

    def test_unreadable(self):
        self.check(False)
        os.mkfifo(self.table)
        self.check(False)
        self.table.unlink()
        regular = self.table.with_suffix(".real")
        regular.write_bytes(self.system + self.user)
        self.table.symlink_to(regular.name)
        self.check(False)
        self.table.unlink()
        regular.rename(self.table)
        directory = self.table.parent.rename(self.table.parent.with_name("real"))
        self.table.parent.symlink_to(directory.name)
        self.check(False)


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
