import re
import struct
import subprocess
import sys
from pathlib import Path


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def convert(path):
    blob = path.read_bytes()
    require(blob[:7] == b"\x7fELF\x02\x01\x01" and
            struct.unpack_from("<HH", blob, 16) == (2, 183), "expected ARM64 Linux executable")
    start, phoff, shoff = struct.unpack_from("<QQQ", blob, 24)
    phsize, phnum, shsize, shnum = struct.unpack_from("<HHHH", blob, 54)
    require(phsize == 56 and 1 <= phnum <= 10 and shsize == 64 and shnum <= 64, "ELF headers")
    programs = [struct.unpack_from("<IIQQQQQQ", blob, phoff+i*phsize) for i in range(phnum)]
    require(all(p[0] in (1, 0x6474e551) and p[1] != 7 for p in programs), "unexpected segment")
    rx, = [p for p in programs if p[0] == 1 and p[6]]
    base, size = rx[3], rx[5]
    require(rx[1:3] == (5, 0) and base % 16384 == 0 and 0 < size == rx[6] <= 65536 and
            size <= len(blob) and base <= start < base+size and start % 4 == 0,
            "unexpected framebuffer client layout")
    parts = [struct.unpack_from("<IIQQQQIIQQ", blob, shoff+i*shsize) for i in range(shnum)]
    text, = [s for s in parts if s[2] & 4 and s[5]]
    require(text[3] == start and text[4] == start-base and
            text[4]+text[5] <= size and text[5] % 4 == 0, "unexpected code")
    rel, = [s for s in parts if s[1] == 4 and s[7] == parts.index(text)]
    require(rel[4]+rel[5] <= len(blob) and rel[5], "missing code relocations")
    for pc, info, _ in struct.iter_unpack("<QQq", blob[rel[4]:rel[4]+rel[5]]):
        require(start <= pc < start+text[5] and info & 0xffffffff in (274, 275, 277, 278, 282, 283,
                                                                     284, 285, 286, 299),
                "non-position-independent code")
    code = blob[text[4]:text[4]+text[5]]
    calls = [i for i, (word,) in enumerate(struct.iter_unpack("<I", code))
             if word & 0xffe0001f == 0xd4000001]
    require(calls == [6] and struct.unpack_from("<5I", code, 16) ==
            (0xf81f0ffe, 0xaa0603e8, 0xd4000001, 0xf84107fe, 0xd65f03c0),
            "expected one call site with link register save and restore")
    listing = subprocess.check_output(["aarch64-linux-gnu-objdump", "-d", str(path)], text=True)
    require(not re.search(r"\b[wx]18\b|tpidr", listing, re.I), "platform register or thread pointer")
    entry = start-base
    gate = entry+4*calls[0]
    lines = [".text", ".p2align 14"]

    def raw(a, b):
        for i in range(a, b, 48):
            lines.append(".byte " + ",".join(str(x) for x in blob[i:min(i+48, b)]))

    raw(0, entry)
    lines.extend([".globl _ash_start", "_ash_start:"])
    raw(entry, gate)
    lines.append("bl _ash_service")
    raw(gate+4, size)
    print(f"Bound one Linux syscall gate, preserving {size-4} other load bytes")
    return "\n".join(lines)+"\n"


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python3 tools/canvas.py build/canvas.elf build/canvas.s")
    Path(sys.argv[2]).write_text(convert(Path(sys.argv[1])))
