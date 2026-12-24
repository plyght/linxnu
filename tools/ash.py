import re
import struct
import subprocess
import sys
from pathlib import Path


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def emit(source, out, darwin):
    image = source.read_bytes()

    def at(fmt, offset):
        return struct.unpack_from("<" + fmt, image, offset)

    def write(line):
        print(line, file=out)

    def page(reg, label, offset=0):
        suffix = "@PAGE" if darwin else ""
        return f"adrp x{reg}, {label}{suffix}+{offset}"

    require(image[:7] == b"\x7fELF\x02\x01\x01" and at("HH", 16) == (3, 183),
            "expected the static PIE shell test build")
    entry, phoff, shoff = at("QQQ", 24)
    phsize, phnum, shsize, shnum, shnames = at("HHHHH", 54)
    require(phoff == 64 and phsize == 56 and phnum < 64 and shsize == 64, "ELF layout")
    ph = [at("IIQQQQQQ", phoff + i * phsize) for i in range(phnum)]
    require(not any(p[0] in (3, 7) for p in ph), "interpreter or extra TLS segment")
    rx, rw = [p for p in ph if p[0] == 1]
    require(rx[1:4] == (5, 0, 0) and rx[5] == rx[6] and rw[1] == 6 and
            rx[5] <= rw[3] and rw[5] <= rw[6] <= 1 << 22 and
            rw[2] + rw[5] <= len(image), "expected RX and RW load segments")
    base = rw[3] & ~16383
    limit = rw[3] + rw[6]
    require(rx[5] <= base and rx[5] < 1 << 23, "overlapping or excessive segments")
    code = image[:rx[5]]
    data = bytearray(limit - base)
    data[rw[3]-base:rw[3]-base+rw[5]] = image[rw[2]:rw[2]+rw[5]]
    rows = [at("IIQQQQIIQQ", shoff + i * shsize) for i in range(shnum)]

    def buf(row):
        require(row[4] + row[5] <= len(image), "section past end")
        return image[row[4]:row[4]+row[5]]

    names = buf(rows[shnames])
    sections = {names[r[0]:names.index(0, r[0])].decode(): r for r in rows}
    text = sections[".text"]
    require([r for r in rows if r[2] & 4 and r[5]] == [text] and
            text[3] <= entry < text[3] + text[5] <= len(code), "unexpected code layout")

    def relocations(row):
        for pc, info, addend in struct.iter_unpack("<QQq", buf(row)):
            yield pc, info & 0xffffffff, addend

    def label(value):
        if 0 <= value < len(code):
            return "_ash_text", value
        if base <= value <= limit:
            return "_ash_data", value - base
        raise ValueError(f"unmapped address {value:#x}")

    refs = {}
    for pc, kind, _ in relocations(sections[".rela.text"]):
        if kind in (0, 277, 278, 282, 283, 284, 285, 286, 299, 312, 313):
            continue
        require(kind in (275, 311), f"unsupported code relocation {kind}")
        insn, = at("I", pc)
        require(insn & 0x1f000000 == 0x10000000, "expected ADRP or page-aligned ADR")
        imm = ((insn >> 29) & 3) | (((insn >> 5) & 0x7ffff) << 2)
        delta = (imm ^ 0x100000) - 0x100000
        dest = (pc & ~4095) + delta * 4096 if insn >> 31 else pc + delta
        require(dest % 4096 == 0, "address relaxation mismatch")
        refs[pc] = page(insn & 31, *label(dest))

    pointers = {}
    for pc, kind, value in relocations(sections[".rela.dyn"]):
        require(kind == 1027 and rw[3] <= pc <= limit - 8 and pc % 8 == 0,
                f"unsupported data relocation {kind}")
        target, offset = label(value)
        pointers[pc-base] = f".quad {target}+{offset}"
    for section in (".rela.data", ".rela.data.rel.ro"):
        if section in sections:
            for pc, kind, _ in relocations(sections[section]):
                require(kind == 257 and pc-base in pointers, "unresolved data reference")

    listing = subprocess.check_output(["aarch64-linux-gnu-objdump", "-d", str(source)], text=True)
    require(not re.search(r"\b[wx]18\b", listing), "this build uses the Apple platform register")
    adapters = {}
    for line in listing.splitlines():
        match = re.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(.*)$", line)
        if not match:
            continue
        pc, op = (int(x, 16) for x in match.groups()[:2])
        asm = match[3]
        if asm.startswith("svc"):
            require(op == 0xd4000001, "unexpected syscall convention")
            adapters[pc] = ["str x30,[sp,#-16]!", "bl _ash_service", "ldr x30,[sp],#16"]
        elif "tpidr_el0" in asm.lower():
            reg = op & 31
            scratch = 10 if reg == 9 else 9
            low = "Lash_tls@PAGEOFF" if darwin else ":lo12:Lash_tls"
            require(reg < 31 and op & ~31 in (0xd53bd040, 0xd51bd040), "unsupported TLS access")
            if op & ~31 == 0xd53bd040:
                adapters[pc] = [page(reg, "Lash_tls"), f"ldr x{reg},[x{reg},{low}]"]
            else:
                adapters[pc] = [f"str x{scratch},[sp,#-16]!", page(scratch, "Lash_tls"),
                                f"str x{reg},[x{scratch},{low}]", f"ldr x{scratch},[sp],#16"]
        else:
            continue
        require(at("I", pc)[0] == op and pc not in refs, "instruction mismatch")
        refs[pc] = f"b Lash_site_{pc}"
    require(adapters and pointers and len(refs) > len(adapters), "missing shell bindings")
    for pc in range(text[3], text[3]+text[5], 4):
        op, = at("I", pc)
        if op == 0xd4000001 or op & ~31 in (0xd53bd040, 0xd51bd040):
            require(pc in adapters, "unhandled shell operation")

    def raw(blob, start, end):
        for pos in range(start, end, 64):
            chunk = blob[pos:min(end, pos+64)]
            if len(chunk) % 4:
                write(".byte " + ",".join(str(b) for b in chunk))
            else:
                write(".long " + ",".join(hex(i) for i, in struct.iter_unpack("<I", chunk)))

    write(".text\n.p2align 14\n.globl _ash_text\n_ash_text:")
    cursor = 0
    for pc in sorted(set(refs) | {entry}):
        require(cursor <= pc < len(code), "invalid code position")
        raw(code, cursor, pc)
        if pc == entry:
            write(".globl _ash_start\n_ash_start:")
        cursor = pc
        if pc in refs:
            write(refs[pc])
            cursor += 4
        if pc in adapters:
            write(f"Lash_resume_{pc}:")
    raw(code, cursor, len(code))
    write(".globl _ash_text_end\n_ash_text_end:\n.p2align 2")
    for pc, lines in adapters.items():
        write(f"Lash_site_{pc}:")
        for instruction in lines:
            write(instruction)
        write(f"b Lash_resume_{pc}")
    write(".data\n.p2align 14\n.globl _ash_data\n_ash_data:")
    cursor = 0
    for offset, directive in sorted(pointers.items()):
        raw(data, cursor, offset)
        write(directive)
        cursor = offset + 8
    raw(data, cursor, len(data))
    write(".globl _ash_data_end\n_ash_data_end:\n.p2align 3\nLash_tls:\n.quad 0")
    calls = sum(len(a) == 3 for a in adapters.values())
    print(f"Bound {calls} syscall sites and {len(adapters)-calls} thread pointer accesses")


if __name__ == "__main__":
    with open(sys.argv[2], "w") as output:
        emit(Path(sys.argv[1]), output, "--linux" not in sys.argv[3:])
