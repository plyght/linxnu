import hashlib
import os
import re
import stat
import struct
from pathlib import Path

from catalog import ELFS, PROGRAMS, ROOT

PAGE = 16384
MAX_FILE = 32 << 20
MAX_PLAN = 64 << 20
MAX_IMAGES = 32
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,62}")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def load(path, expected):
    require(ELFS.get(path.relative_to(ROOT)) == expected, "image is not in the signed package catalog")
    require(not any(p.is_symlink() for p in path.parents), "unexpected image directory link")
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode), "image must be a regular file")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(os.path.samestat(before, info) and stat.S_ISREG(info.st_mode) and
                64 <= info.st_size <= MAX_FILE, "invalid ELF file")
        data = stream.read(info.st_size + 1)
    require(len(data) == info.st_size and hashlib.sha256(data).hexdigest() == expected,
            "changed image " + str(path))
    return Elf(path.name, data)


class Elf:
    def __init__(self, name, data):
        require(NAME.fullmatch(name), "invalid ELF basename")
        self.name = name
        self.data = data
        require(data[:7] == b"\x7fELF\x02\x01\x01" and self.at("HHI", 16) == (3, 183, 1),
                "expected little-endian AArch64 ELF64 ET_DYN")
        self.entry, phoff, shoff = self.at("QQQ", 24)
        ehsize, phsize, phnum, shsize, shnum, names = self.at("HHHHHH", 52)
        require(ehsize == 64 and phoff == 64 and phsize == 56 and shsize == 64 and
                2 <= phnum <= 64 and 1 <= names < shnum <= 4096, "invalid ELF header")
        self.ph = [self.at("IIQQQQQQ", phoff + phsize * i) for i in range(phnum)]
        for p in self.ph:
            require(p[2] + p[5] <= len(data), "segment outside file")
            require(p[0] != 0x6474e551 or not p[1] & 1, "executable stack")
        self.rx, self.rw = self.phdr(1)
        rx, rw = self.rx, self.rw
        self.base = rw[3] & -PAGE
        self.end = rw[3] + rw[6]
        require(rx[1:4] == (5, 0, 0) and rx[5] == rx[6] <= self.base and
                phoff + phnum * phsize <= rx[5], "invalid RX image")
        require(rw[1] == 6 and rw[5] <= rw[6] <= MAX_FILE and self.end < 1 << 31 and
                rw[2] % PAGE == rw[3] - self.base, "invalid RW image")
        require(self.entry < rx[5] and self.entry % 4 == 0, "entry outside RX")
        relro, = self.phdr(0x6474e552)
        self.relro = relro[3] + relro[6] - self.base
        require(relro[3] == rw[3] and 0 < self.relro <= self.end - self.base and self.relro % PAGE == 0,
                "RELRO must cover complete pages")
        if self.phdr(7):
            tls, = self.phdr(7)
            require(rw[3] <= tls[3] and tls[3] + tls[6] <= self.end and tls[5] <= tls[6], "invalid TLS")
        self.interp = None
        if self.phdr(3):
            ip, = self.phdr(3)
            self.interp = self.string(data[ip[2]:ip[2] + ip[5]], 0)
            require(self.interp in ("/lib/ld-linux-aarch64.so.1", "/usr/lib/ld-linux-aarch64.so.1"),
                    "unsupported interpreter")
        rows = [self.at("IIQQQQIIQQ", shoff + i * shsize) for i in range(shnum)]
        self.read_sections(rows, self.read(rows[names]))
        self.read_dynamic()

    def at(self, fmt, offset):
        require(0 <= offset <= len(self.data) - struct.calcsize("<" + fmt), "truncated ELF record")
        return struct.unpack_from("<" + fmt, self.data, offset)

    def read(self, row):
        require(row[4] + row[5] <= len(self.data), "truncated section")
        return self.data[row[4]:row[4] + row[5]]

    @staticmethod
    def string(pool, start):
        require(0 <= start < len(pool), "invalid string offset")
        end = pool.find(b"\0", start)
        require(start <= end <= start + 255, "invalid ELF string")
        return pool[start:end].decode("ascii")

    def phdr(self, tag):
        return [p for p in self.ph if p[0] == tag]

    def read_sections(self, rows, names):
        self.sections = {}
        for row in rows:
            name = self.string(names, row[0])
            require(name not in self.sections, "non-unique section name")
            if row[1] != 8:
                require(row[4] + row[5] <= len(self.data), "section outside file")
            if row[2] & 4:
                require(row[2] & 2 and not row[2] & 1 and not (row[3] | row[5]) & 3 and
                        row[3] == row[4] and row[3] + row[5] <= self.rx[5], "bad executable section")
            self.sections[name] = row
        require(".text" in self.sections and ".dynamic" in self.sections, "missing ELF sections")
        for key, size in ((".dynamic", 16), (".rela.plt", 24), (".rela.dyn", 24),
                          (".relr.dyn", 8), (".dynsym", 24)):
            if key not in self.sections:
                continue
            row = self.sections[key]
            require(row[9] == size and row[5] % size == 0, "unexpected record size")
            if key.startswith(".rela"):
                for addr, info, _ in struct.iter_unpack("<QQq", self.read(row)):
                    width = 16 if info & 0xffffffff == 1031 else 8
                    require(self.rw[3] <= addr and addr + width <= self.end,
                            "relocation target outside RW")

    def read_dynamic(self):
        dyn, = self.phdr(2)
        require(self.sections[".dynamic"][3:6] == (dyn[3], dyn[2], dyn[5]),
                "mismatched dynamic table")
        tags = {}
        for tag, value in struct.iter_unpack("<QQ", self.read(self.sections[".dynamic"])):
            if tag == 0:
                break
            tags.setdefault(tag, []).append(value)
        else:
            raise ValueError("unterminated PT_DYNAMIC")
        require(not any(t in tags for t in (15, 22, 29, 0x7fffffff, 0x7ffffffd, 0x6ffffefc, 0x6ffffefb))
                and not (tags.get(30, [0])[0] & 4), "unsupported path, text relocation, filter or audit tag")
        strbase, = tags.get(5, [])
        strsize, = tags.get(10, [])
        require(strbase + strsize <= self.rx[5], "invalid dynamic string table")
        strings = self.data[strbase:strbase + strsize]
        self.needed = [self.string(strings, n) for n in tags.get(1, [])]
        soname, = tags.get(14, [None])
        self.soname = self.string(strings, soname) if soname is not None else None
        require(all(NAME.fullmatch(s) for s in self.needed + ([self.soname] if self.soname else [])),
                "invalid dependency name")


def closure(program):
    require(program in PROGRAMS, "unapproved program")
    entry = Path("usr/bin", program)
    objects = {}
    queue = [entry]
    size = 0
    for path in queue:
        if path in objects:
            continue
        require(path in ELFS, "missing approved dependency " + str(path))
        elf = load(ROOT / path, ELFS[path])
        if path == entry:
            require(elf.interp and elf.entry and not elf.soname, "invalid main executable")
            queue.append(Path("usr/lib", Path(elf.interp).name))
        else:
            require(elf.soname == path.name, "unexpected SONAME")
        objects[path] = elf
        size += (elf.rx[5] + PAGE - 1) & -PAGE
        size += (elf.end - elf.base + PAGE - 1) & -PAGE
        require(len(objects) <= MAX_IMAGES and size <= MAX_PLAN, "dependency plan too large")
        queue.extend(Path("usr/lib", dependency) for dependency in elf.needed)
    return list(objects.values())
