import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from elf import Elf, require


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


if __name__ == "__main__":
    check("events-guest.elf", False)
    check("libevents.so.1", True)
    print("PASS separate code, read-only data, library mapping and malformed ELF segment checks")
