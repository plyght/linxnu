import hashlib
import io
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
import desktop_packages as desktop
import unwind
from aurora import package_builds
from desktop import INDEXES, graph
from fetch import CACHE, KEYRING, verify


def archive(name, data, kind):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:xz") as stream:
        member = tarfile.TarInfo(name)
        member.type = kind
        if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
            member.linkname = "../outside"
            stream.addfile(member)
        else:
            member.size = len(data)
            stream.addfile(member, io.BytesIO(data))
    return output.getvalue()


class PackageTests(unittest.TestCase):
    def test_profiles(self):
        profiles = {name: desktop.desktop_packages(name)[1] for name in desktop.PROFILES}
        current = profiles["aurora"]
        base = profiles["aurora-262"]
        arch = profiles["arch"]
        self.assertEqual(current.keys(), base.keys())
        self.assertEqual(current.keys(), arch.keys())
        self.assertEqual({p for p in current if current[p] != base[p]}, set(desktop.BASE_LIBS))
        self.assertEqual(len({p for p in current if current[p] != arch[p]}), 4)
        self.assertEqual(len({p for p in arch if arch[p] != base[p]}), 6)
        self.assertEqual(profiles.keys(), INDEXES.keys())
        zlib = Path("usr/lib/libz.so.1")
        for profile in ("aurora", "aurora-262"):
            variant = profile + "-zlib-ng"
            self.assertEqual(profiles[variant], profiles[profile] | {zlib: arch[zlib]})
            builds = package_builds(variant)
            self.assertEqual(builds, package_builds(profile) | {zlib: package_builds("arch")[zlib]})
            self.assertNotEqual(INDEXES[variant], INDEXES[profile])

    def test_closure(self):
        observed = set()
        for program, count in desktop.IMAGE_COUNTS.items():
            images = graph(program)
            self.assertEqual(len(images), count)
            self.assertEqual(images[0].name, program)
            observed.update(image.name for image in images)
        self.assertEqual(desktop.WAYLAND_SERVER.name in observed, not desktop.AURORA)
        self.assertEqual(observed | {desktop.WAYLAND_SERVER.name}, {path.name for path in desktop.ELFS})
        self.assertIn(Path("usr/lib/libproxy/libpxbackend-1.0.so"), desktop.ELFS)
        for name in desktop.ELFS:
            self.assertEqual(hashlib.sha256(desktop.read(name)).hexdigest(), desktop.ELFS[name])

    def test_unwind(self):
        with self.assertRaises(ValueError):
            unwind.number(b"\x80", 0, 1)
        with self.assertRaises(ValueError):
            unwind.number(b"\x80" * 12, 0, 12)
        self.assertEqual(unwind.number(b"\x7f", 0, 1, True), (-1, 1))
        from elf import Elf
        for name, expected in (("niri", 1), ("quickshell", 10)):
            elf = Elf(name, desktop.read(desktop.PROGRAMS[name]))
            data, sections = elf.prepared()
            fields = set(unwind.frame_fields(data, sections))
            targets = [unwind.relative(data, p, width, elf.rx[5]) for p, width in fields]
            writable = [p for p in targets if p]
            self.assertEqual(len(writable), expected)
            self.assertTrue(all(elf.base <= p <= elf.end - 8 for p in writable))
            for key in (".eh_frame", ".gcc_except_table"):
                changed = bytearray(data)
                start = sections[key][3]
                changed[start:start + 8] = b"\xff" * 8 if key == ".eh_frame" else b"\0" * 8
                with self.assertRaises(ValueError):
                    list(unwind.frame_fields(changed, sections))

    def test_wrong_signature(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder).resolve()
            key = CACHE / Path(KEYRING).name
            size, digest, signature = desktop.pins(KEYRING)
            verify(work, KEYRING, desktop.regular(key, size, digest),
                   desktop.regular(Path(str(key) + ".sig"), 566, signature))
            first, second = list(desktop.DESKTOP)[:2]
            data = (CACHE / Path(first).name).read_bytes()
            wrong = (CACHE / (Path(second).name + ".sig")).read_bytes()
            with self.assertRaises(ValueError):
                verify(work, first, data, wrong)

    def test_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            file = root / "package"
            file.write_bytes(b"changed")
            digest = hashlib.sha256(b"current").hexdigest()
            with self.assertRaises(ValueError):
                desktop.regular(file, 7, digest)
            link = root / "link"
            link.symlink_to(file.name)
            with self.assertRaises(ValueError):
                desktop.regular(link, 7, hashlib.sha256(b"changed").hexdigest())
        with self.assertRaises(ValueError):
            desktop.read("../usr/bin/niri")

    def test_member_rejections(self):
        path = min(desktop.FILES, key=lambda p: desktop.FILES[p][0])
        name = path.as_posix()
        data = desktop.read(path)
        size, digest = desktop.FILES[path]
        members = {name: [name, size, digest]}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                with self.assertRaises(ValueError):
                    desktop.unpack(archive(name, data, kind), members, root)
            with self.assertRaises(ValueError):
                desktop.unpack(archive(name, data[:-1] + bytes([data[-1] ^ 1]), tarfile.REGTYPE),
                               members, root)
            package = archive(name, data, tarfile.REGTYPE)
            for unsafe in ("../escape", "/absolute", "usr/lib/../bin/niri"):
                with self.assertRaises(ValueError):
                    desktop.unpack(package, {unsafe: [name, size, digest]}, root)
                with self.assertRaises(ValueError):
                    desktop.unpack(package, {name: [unsafe, size, digest]}, root)
            self.assertEqual(list(root.iterdir()), [])
            (root / "usr").symlink_to(".")
            with self.assertRaises(ValueError):
                desktop.unpack(package, members, root)


if __name__ == "__main__":
    unittest.main()
