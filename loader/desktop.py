import hashlib
import json
import struct
import sys
import tempfile
from pathlib import Path

import alsa
import plan
import unwind
from desktop_packages import ELFS, IMAGE_COUNTS, PROFILE, PROGRAMS, ROOT, desktop_packages
from elf import closure, load, require

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "threads"))
from emit import ThreadImage

INDEXES = {
    "arch": "2ec1958643def34ea1871e8eaf026ff6f4d2db903a575aed2cbfd2f5022b77db",
    "aurora": "aa224ba1fb5963ac9676a0f6c560ab1912d476177959092a95203adb5342a121",
    "aurora-262": "a4903f87088680919c8746c6e022a6f48011226a936052f6558f606c92e956a2",
    "aurora-zlib-ng": "4124d618fb8a0b59658a4e7ef44cbe86cafa2afb1102a8f9472a650a014f441c",
    "aurora-262-zlib-ng": "b922f8fdf14d884f2f5bbf64274df6bdd6d30dd055944306457715e5d6719f41",
}
INDEX = INDEXES[PROFILE]
INDEX_PATH = Path("build/desktop-index.json")
AURORA_INDEX = Path("build/aurora-index.json")
INLINE_DATA = {
    ("libgnutls.so.30", "7b21c9d866e383357450cc7006f5872b4e0554da1bc6da2751269bdac058e8b0"): (
        "568091da5cb4b2a71f05a0f83c200c1fa1bdb7c5453c51cc688eae1f66f74350",
        ((0x181cc0, 0x181d44), (0x182bc0, 0x182d08), (0x184a80, 0x184d4c))),
    ("libleancrypto.so.1.9", "a5688fbcf9437a67c17c8019450cefa893a61ecf563555a783faf3b485a90973"): (
        "465191aa0eb2087c63c1ac05fa44d4cb3f1446bf2226f55a285a6815e4487cdb",
        ((0xf0474, 0xf0478), (0xf047c, 0xf0484), (0xf0494, 0xf0498), (0xf04a8, 0xf04ac),
         (0xf04c4, 0xf04dc), (0xf04f8, 0xf04fc), (0xf0500, 0xf0504), (0xf0524, 0xf052c),
         (0xf0578, 0xf057c), (0xf0580, 0xf0588), (0xf0598, 0xf059c), (0xf05ac, 0xf05b0),
         (0xf05cc, 0xf0600), (0xf1cbc, 0xf1ce8), (0xf1d00, 0xf1e40), (0xf3c40, 0xf3f04),
         (0x101500, 0x10155c), (0x103280, 0x1032b0), (0x106100, 0x106200), (0x106d20, 0x106d6c))),
}


def graph(program):
    images = closure(program, ROOT, ELFS, PROGRAMS)
    require(len(images) == IMAGE_COUNTS[program], "unexpected desktop image count")
    return images


def index_bytes():
    index = {}
    with tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp:
        target = Path(tmp, "verified.elf")
        for path, digest in sorted(ELFS.items()):
            require(path.name not in index, "ambiguous desktop library name")
            index[path.name] = plan.annotations(load(ROOT / path, digest, ROOT, ELFS), target, embedded_data=True)
    encoded = (json.dumps(index, sort_keys=True, separators=(",", ":")) + "\n").encode()
    plan.distro.digest(encoded, INDEX, "desktop operand index")
    return encoded


def pixman_frames(data, shadow):
    start = struct.pack("<4I", 0xa9bf7bfd, 0x910003fd, 0xd103a3ff, 0xd10103bd)
    finish = struct.pack("<3I", 0x910003bf, 0xa8c17bfd, 0xd65f03c0)
    frames = []
    offset = 0
    while (offset := data.find(start, offset)) >= 0:
        pc = offset + 8
        end = data.find(finish, pc, pc + 2048)
        require(not pc % 4 and end > pc and not end % 4 and pc + 36 in shadow and end - 24 in shadow and
                struct.unpack_from("<I", data, pc + 36)[0] == 0xa9364fb2 and
                struct.unpack_from("<I", data, end - 24)[0] == 0xa9764fb2, "unexpected Pixman NEON frame")
        frames.append((pc, end))
        offset = end + len(finish)
    require(len(frames) == 44, "incomplete Pixman NEON frame coverage")
    return frames


class DesktopImage(ThreadImage):
    def __init__(self, elf, ordinal, linux, annotations, folder):
        super().__init__(elf, ordinal, linux, annotations)
        self.folder = folder
        self.part = self.name

    def byte_switch(self, pc):
        return alsa.rate_switch(self, pc) or super().byte_switch(pc)

    def call(self, name):
        return "\n".join((self.page(30, name), f"add x30,x30,{self.low(name)}", "blr x30"))

    def metadata(self):
        super().metadata()
        unwind.rebase(self)

    def instructions(self, shadow):
        super().instructions(shadow)
        if self.elf.name == "libpixman-1.so.0":
            for pc, end in pixman_frames(self.image, shadow):
                require(pc not in self.refs and end not in self.refs and end < self.rx[5],
                        "overlapping Pixman stack adjustment")
                self.refs[pc] = (4, "sub sp,sp,#240")
                self.stats["aligned_frames"] += 1

    def emit(self, data=False):
        return super().emit(data, self.folder / (self.part + (".data" if data else ".text")))


class LiteralImage(DesktopImage):
    def __init__(self, elf, ordinal, linux, mapping):
        expected, ranges = mapping
        text = elf.sections[".text"]
        previous = text[3]
        self.literals = set()
        for start, end in ranges:
            require(previous <= start < end <= text[3] + text[5] and not (start | end) & 3,
                    "invalid inline data range")
            self.literals.update(range(start, end, 4))
            previous = end
        sites, calls, tls = plan.annotations(elf, embedded_data=True)
        annotations = ([pc for pc in sites if pc not in self.literals], calls, tls)
        encoded = json.dumps(annotations, separators=(",", ":")).encode()
        plan.distro.digest(encoded, expected, elf.name + " operand index")
        super().__init__(elf, ordinal, linux, annotations, None)
        require(all(self.literals.isdisjoint(range(pc, pc + length, 4))
                    for pc, (length, _) in self.refs.items()), "relocation overlaps inline data")

    def instruction(self, pc, op, shadow):
        if pc not in self.literals:
            super().instruction(pc, op, shadow)


class CommandImages:
    def __init__(self, profile=None):
        selected = PROFILE if profile is None else profile
        require(selected in INDEXES, "Unknown command profile")
        files = ELFS
        if selected != PROFILE:
            files = {p: digest for p, (_, digest) in desktop_packages(selected)[1].items()}
        index_path = AURORA_INDEX if profile == "aurora" and not INDEX_PATH.exists() else INDEX_PATH
        self.verified = {}
        for catalog, path, digest in ((plan.ELFS, plan.INDEX_PATH, plan.INDEX), (files, index_path, INDEXES[selected])):
            if not path.is_file():
                continue
            require(not path.is_symlink(), "Redirected command operand index")
            encoded = path.read_bytes()
            plan.distro.digest(encoded, digest, "command operand index")
            index = json.loads(encoded)
            for name, expected in catalog.items():
                self.verified[name.name, expected] = index[name.name]

    def prepare(self, elf, ordinal, linux):
        key = (elf.name, hashlib.sha256(elf.data).hexdigest())
        if key in INLINE_DATA:
            return LiteralImage(elf, ordinal, linux, INLINE_DATA[key])
        position = self.verified.get(key)
        if position is None:
            position = plan.annotations(elf)
        return DesktopImage(elf, ordinal, linux, position, None)

    def backing(self, objects, path):
        folder = path.with_suffix(".parts")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        for obj in objects:
            obj.folder = folder
            obj.part = hashlib.sha256(obj.image).hexdigest()


def build(program, linux):
    encoded = INDEX_PATH.read_bytes()
    plan.distro.digest(encoded, INDEX, "desktop operand index")
    index = json.loads(encoded)
    images = graph(program)
    folder = Path("build", "objects-" + program)
    folder.mkdir(exist_ok=True)
    objects = [DesktopImage(e, i, linux, index[e.name], folder) for i, e in enumerate(images)]
    with Path("build", "desktop-" + program + ".s").open("w") as out:
        plan.emit(objects, linux, out, adjacent=True)
    print(f"{program} uses {len(objects)} verified ELF files")
    if linux:
        print(" ".join(f"-Wl,--defsym,{o.delta}={o.data}-{o.text}" for o in objects))


if __name__ == "__main__":
    if sys.argv[1:] == ["--index"]:
        INDEX_PATH.write_bytes(index_bytes())
    else:
        require(len(sys.argv) in (2, 3) and sys.argv[2:] in ([], ["--linux"]), "invalid arguments")
        build(sys.argv[1], "--linux" in sys.argv)
