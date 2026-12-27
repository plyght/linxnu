import hashlib
import os
import re
import stat
import struct
from pathlib import Path

from catalog import ELFS, PROGRAMS, ROOT

PAGE = 16384
MAX_FILE = 32 << 20
MAX_PLAN = 256 << 20
MAX_IMAGES = 256
QT_PLUGINS = {
    "libqt-plugin-wayland-egl.so": Path("usr/lib/qt6/plugins/wayland-graphics-integration-client"),
    "libqtqmlcoreplugin.so": Path("usr/lib/qt6/qml/QtCore"),
    "libqwayland.so": Path("usr/lib/qt6/plugins/platforms"),
    "libxdg-shell.so": Path("usr/lib/qt6/plugins/wayland-shell-integration"),
    "libeffectsplugin.so": Path("usr/lib/qt6/qml/QtQuick/Effects"),
    "libqmlshapesplugin.so": Path("usr/lib/qt6/qml/QtQuick/Shapes"),
    "libqtquickcontrols2basicstyleplugin.so": Path("usr/lib/qt6/qml/QtQuick/Controls/Basic"),
    "libqtquickcontrols2fusionstyleimplplugin.so": Path("usr/lib/qt6/qml/QtQuick/Controls/Fusion/impl"),
    "libqtquickcontrols2fusionstyleplugin.so": Path("usr/lib/qt6/qml/QtQuick/Controls/Fusion"),
    "libqtquickcontrols2implplugin.so": Path("usr/lib/qt6/qml/QtQuick/Controls/impl"),
    "libqtquickcontrols2plugin.so": Path("usr/lib/qt6/qml/QtQuick/Controls"),
    "libqtquicktemplates2plugin.so": Path("usr/lib/qt6/qml/QtQuick/Templates"),
    "libquickwindowplugin.so": Path("usr/lib/qt6/qml/QtQuick/Window"),
}
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,62}")
PYTHON_EXTENSIONS = tuple(Path("usr/lib/python3.14/lib-dynload", f"{name}.cpython-314-aarch64-linux-gnu.so")
                          for name in ("math", "array", "_json", "_struct"))


def library_runpath(name, directory):
    return (directory in ("/usr/lib", "/usr/lib/libproxy") or
            name == "libtinysparql-3.0.so.0" and directory == "/usr/lib/tinysparql-3.0" or
            name == "vim" and directory == "/usr/lib/perl5/5.44/core_perl/CORE")


def qt_runpath(name, directory):
    base = QT_PLUGINS.get(name)
    return base is not None and directory == "$ORIGIN/" + "../" * (len(base.parts) - 2)


def file_digests(data):
    chunk = 65536
    return b"".join(hashlib.sha256(data[offset:offset + chunk]).digest()
                    for offset in range(0, len(data), chunk))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def load(path, expected, root=ROOT, catalog=ELFS):
    require(catalog.get(path.relative_to(root)) == expected, "image is not in the signed package catalog")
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
    def __init__(self, name, data, *, extension=None):
        require(NAME.fullmatch(name) or (extension in PYTHON_EXTENSIONS and name == extension.name),
                "invalid ELF basename")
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
        self.loads = self.phdr(1)
        self.split = len(self.loads) in (3, 4)
        if self.split:
            self.rx, self.rw = self.split_layout()
        else:
            require(len(self.loads) == 2, "unsupported number of load segments")
            self.rx, self.rw = self.loads
        self.code = self.loads[int(self.split)]
        rx, rw = self.rx, self.rw
        self.base = rw[3] & -PAGE
        self.end = rw[3] + rw[6]
        require(rx[1:4] == (5, 0, 0) and rx[5] == rx[6] <= self.base and
                phoff + phnum * phsize <= rx[5], "invalid RX image")
        require(rw[1] == 6 and rw[5] <= rw[6] <= MAX_FILE and self.end < 1 << 31 and
                rw[2] % PAGE == rw[3] - self.base, "invalid RW image")
        require((not self.entry or self.code[3] <= self.entry < self.code[3] + self.code[5]) and self.entry % 4 == 0,
                "entry outside RX")
        relro, = self.phdr(0x6474e552)
        protected_end = relro[3] + relro[6]
        first_writable = next(p for p in self.loads if p[1] == 6)
        require(relro[3] == rw[3] and relro[6] and relro[6] <= first_writable[6]
                and protected_end % 4096 == 0, "invalid RELRO span")
        self.relro = (protected_end & -PAGE) - self.base
        require(self.relro or not self.phdr(3), "executable has no full RELRO page")
        self.interp = None
        if self.phdr(3):
            ip, = self.phdr(3)
            self.interp = self.string(data[ip[2]:ip[2] + ip[5]], 0)
            require(self.interp in ("/lib/ld-linux-aarch64.so.1", "/usr/lib/ld-linux-aarch64.so.1"),
                    "unsupported interpreter")
        rows = [self.at("IIQQQQIIQQ", shoff + i * shsize) for i in range(shnum)]
        self.read_sections(rows, self.read(rows[names]))
        if self.phdr(7):
            tls, = self.phdr(7)
            if tls[3] < rw[3]:
                self.check_zero_tls(tls, first_writable)
            else:
                require(tls[3] + tls[6] <= self.end and tls[5] <= tls[6], "invalid TLS")
        self.read_dynamic()
        self.headers = self.library_headers() if self.split and not self.interp else self.ph

    def check_zero_tls(self, tls, writable):
        _, flags, offset, address, physical, stored, size, align = tls
        require(self.split and not self.interp and flags == 4 and offset == writable[2] and
                address == physical and stored == 0 and 0 < size <= PAGE and
                0 < align <= PAGE and not align & (align - 1) and not (address | offset) & (align - 1) and
                self.rx[5] <= address < self.rx[5] + align and address + size <= self.base, "invalid zero TLS")
        sections = [(name, row) for name, row in self.sections.items() if row[2] & 0x400]
        require(len(sections) == 1 and sections[0][0] == ".tbss" and
                sections[0][1][1:] == (8, 0x403, address, offset, size, 0, 0, align, 0), "invalid TLS section")

    def split_layout(self):
        ro = self.loads[0]
        flags = [p[1] for p in self.loads]
        require(flags in ([4, 5, 6], [4, 5, 4, 6], [4, 5, 6, 6]) and
                ro[2] == ro[3] == 0 and 64 + len(self.ph) * 56 <= ro[5] and
                all(p[5] == p[6] for p in self.loads if p[1] != 6), "unsupported split ELF")
        for i, segment in enumerate(self.loads):
            _, _, offset, address, _, length, size, align = segment
            require(align >= PAGE and not align & (align - 1) and offset % align == address % align
                    and 0 < length <= size and address + size <= MAX_FILE, "bad segment geometry")
            if i:
                prev = self.loads[i - 1]
                require(prev[2] + prev[5] <= offset and prev[3] + prev[6] <= (address & -PAGE),
                        "overlapping load segments")
        index = flags.index(6)
        last = self.loads[index - 1]
        text_end = last[3] + last[5]
        start = self.loads[index][3]
        data = self.loads[-1]
        stored = data[3] + data[5] - start
        used = data[3] + data[6] - start
        return (1, 5, 0, 0, 0, text_end, text_end, PAGE), (1, 6, start, start, start, stored, used, PAGE)

    def library_headers(self):
        headers = []
        for p in self.ph:
            if p[0] == 1:
                if p == self.loads[0]:
                    p = self.rx
                elif p == self.loads[-1]:
                    p = self.rw
                else:
                    p = (0,) * 8
            elif p[5]:
                require(self.position(p[3], p[5]) == p[2], "inconsistent segment offset")
                p = p[:2] + (p[3],) + p[3:]
            headers.append(p)
        return headers

    def position(self, offset, size):
        for segment in self.loads:
            shift = offset - segment[3]
            if 0 <= shift and shift + size <= segment[5]:
                return segment[2] + shift
        raise ValueError("address outside file-backed segment")

    def prepared(self):
        if not self.split:
            return self.data, self.sections
        image = bytearray(self.rw[2] + self.rw[5])
        for segment in self.loads:
            start, length = segment[3], segment[5]
            image[start:start+length] = self.data[segment[2]:segment[2]+length]
        if self.headers is not self.ph:
            for i, header in enumerate(self.headers):
                struct.pack_into("<IIQQQQQQ", image, 64 + i * 56, *header)
        sections = {}
        for name, row in self.sections.items():
            if row[2] & 2 and row[1] != 8 and row[5]:
                require(self.position(row[3], row[5]) == row[4], "inconsistent allocated section " + name)
                row = row[:4] + (row[3],) + row[5:]
            sections[name] = row
        return bytes(image), sections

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
                        self.code[3] <= row[3] and row[3] + row[5] <= self.code[3] + self.code[5] and
                        self.position(row[3], row[5]) == row[4], "bad executable section")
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
                    require(any(p[3] <= addr and addr + width <= p[3] + p[6]
                                for p in self.loads if p[1] == 6),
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
        require(not any(t in tags for t in (15, 22, 0x7fffffff, 0x7ffffffd, 0x6ffffefc, 0x6ffffefb))
                and not (tags.get(30, [0])[0] & 4), "unsupported path, text relocation, filter or audit tag")
        strbase, = tags.get(5, [])
        strsize, = tags.get(10, [])
        require(strbase + strsize <= self.rx[5], "invalid dynamic string table")
        start = self.position(strbase, strsize)
        strings = self.data[start:start + strsize]
        runpath, = tags.get(29, [None])
        self.runpath = self.string(strings, runpath).split(":") if runpath is not None else []
        require(all(item in ("$ORIGIN", "$ORIGIN/../lib") or library_runpath(self.name, item)
                    or qt_runpath(self.name, item)
                    for item in self.runpath), "unsupported library search directory")
        self.needed = [self.string(strings, n) for n in tags.get(1, [])]
        soname, = tags.get(14, [None])
        self.soname = self.string(strings, soname) if soname is not None else None
        require(all(NAME.fullmatch(s) for s in self.needed + ([self.soname] if self.soname else [])),
                "invalid dependency name")


def dependency(elf, parent, name, catalog):
    require(NAME.fullmatch(name), "unsafe dependency")
    locations = []
    for directory in elf.runpath:
        if directory == "$ORIGIN":
            locations.append(parent)
        elif directory == "$ORIGIN/../lib":
            require(parent in (Path("usr/bin"), Path("usr/lib")), "unsupported origin")
            locations.append(Path("usr/lib"))
        elif qt_runpath(elf.name, directory):
            require(QT_PLUGINS.get(elf.name) == parent, "unsupported Qt plugin origin")
            locations.append(Path("usr/lib"))
        elif library_runpath(elf.name, directory):
            locations.append(Path(directory[1:]))
        else:
            raise ValueError("unsupported runpath")
    locations.append(Path("usr/lib"))
    for directory in locations:
        path = directory / name
        if path in catalog:
            return path
    raise ValueError(f"missing approved dependency {name}")


def closure(program, root=ROOT, catalog=ELFS, programs=PROGRAMS):
    require(program in programs, "unapproved program")
    return resolve(Path("usr/bin", program), catalog, lambda path: load(root / path, catalog[path], root, catalog))


def mapped_size(elf):
    return ((elf.rx[5] + PAGE - 1) & -PAGE) + ((elf.end - elf.base + PAGE - 1) & -PAGE)


def resolve(entry, catalog, read, *, library=False):
    objects = {}
    queue = [entry]
    size = 0
    for path in queue:
        if path in objects:
            continue
        require(path in catalog, "missing approved dependency " + str(path))
        elf = read(path)
        if path == entry and not library:
            require(elf.interp and elf.entry and not elf.soname, "invalid main executable")
            queue.append(Path("usr/lib", Path(elf.interp).name))
        else:
            require(elf.soname == path.name, "unexpected SONAME")
        objects[path] = elf
        size += mapped_size(elf)
        require(len(objects) <= MAX_IMAGES and size <= MAX_PLAN, "dependency plan too large")
        queue.extend(dependency(elf, path.parent, name, catalog) for name in elf.needed)
    return list(objects.values())
