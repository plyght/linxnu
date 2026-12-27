import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from elf import Elf, library_runpath, require


def check(filename, library):
    data = Path("build", filename).read_bytes()
    elf = Elf(filename, data)
    require([p[1] for p in elf.loads] == [4, 5, 4, 6] and (elf.interp is None) == library,
            "expected separate code and read-only data")
    image, sections = elf.prepared()
    require(elf.data == data, "preparation changed source file")
    for name in (".text", ".rodata", ".dynamic", ".data"):
        offset, size = sections[name][4:6]
        require(image[offset:offset + size] == elf.read(elf.sections[name]), "changed section " + name)
    headers = [struct.unpack_from("<IIQQQQQQ", image, 64 + i * 56) for i in range(len(elf.ph))]
    loads = [p for p in headers if p[0] == 1]
    require(headers == elf.headers and loads == ([elf.rx, elf.rw] if library else elf.loads),
            "incorrect dynamic loader view")

    def reject(offset, fmt, value):
        changed = bytearray(data)
        struct.pack_into("<" + fmt, changed, offset, value)
        try:
            Elf(filename, changed)
        except ValueError:
            return
        raise ValueError(f"accepted invalid {filename} field at {offset}")

    ro, code, constants, writable = elf.loads
    reject(24, "Q", constants[3])
    reject(64 + 56 * elf.ph.index(ro) + 4, "I", 7)
    reject(64 + 56 * elf.ph.index(code) + 48, "Q", 4096)
    reject(64 + 56 * elf.ph.index(constants) + 16, "Q", code[3])
    reject(64 + 56 * elf.ph.index(writable) + 8, "Q", constants[2])
    reject(64 + 56 * elf.ph.index(writable) + 4, "I", 7)
    if library:
        zero_tls(filename, elf, data)


def zero_tls(filename, source, data):
    template = bytearray(data)
    tls, = source.phdr(7)
    index = source.ph.index(tls)
    header = 64 + 56 * index
    address = (source.rx[5] + 7) & -8
    offset = source.loads[-1][2]
    struct.pack_into("<IIQQQQQQ", template, header, 7, 4, offset, address, address, 0, 16, 8)
    sections, = struct.unpack_from("<Q", template, 40)
    row = source.sections[".tdata"]
    section = template.index(struct.pack("<IIQQQQIIQQ", *row), sections)
    name = source.sections[".shstrtab"][4] + row[0]
    template[name:name+7] = b".tbss\0\0"
    struct.pack_into("<IIQQQQIIQQ", template, section, row[0], 8, 0x403, address, offset, 16, 0, 0, 8, 0)
    accepted = Elf(filename, template)
    image, _ = accepted.prepared()
    require(image[header:header+56] == template[header:header+56], "changed zero TLS header")
    for location, value in ((header + 32, 1), (header + 40, 0), (header + 48, 3),
                            (header + 16, address + 8), (header + 8, offset - 8),
                            (section + 8, 3), (section + 32, 8)):
        invalid = bytearray(template)
        struct.pack_into("<Q", invalid, location, value)
        try:
            Elf(filename, invalid)
        except ValueError:
            continue
        raise ValueError(f"accepted incompatible zero TLS at {location}")


if __name__ == "__main__":
    core = "/usr/lib/perl5/5.44/core_perl/CORE"
    require(library_runpath("vim", core) and not library_runpath("bash", core) and
            not any(library_runpath("vim", path) for path in (core.lower(), core + "/", core + "/..", core[1:])),
            "unexpected Perl library search path")
    check("events-guest.elf", False)
    check("libevents.so.1", True)
    print("PASS separate code, read-only data, library mapping and malformed ELF segment checks")
