"""Emit arm64 Darwin assembly for the *specific* two-section LKL smoke build.

All relocation is at build/link time. No writable executable memory, runtime
loader, or kext. Both input sections and output fragments are page aligned,
so low 12-bit operands are unchanged. Local relative branches remain local.
This is ordinary AAPCS64 code, not arm64e kernel code.
"""
import struct
import sys
from pathlib import Path


def require(ok, why):
    if not ok:
        raise ValueError(why)


def emit(image, out, symbol="linxnu_run", root=False):
    def at(fmt, offset):
        return struct.unpack_from("<"+fmt, image, offset)

    require(image[:6] == b"\x7fELF\x02\x01" and at("HH", 16) == (3, 183),
            "need an AArch64 little-endian PIE")
    table, = at("Q", 40)
    stride, count, names = at("HHH", 58)
    rows = [at("IIQQQQIIQQ", table + stride*i) for i in range(count)]

    def buf(row):
        return image[row[4]:row[4]+row[5]]

    def string(pool, start):
        return pool[start:pool.index(0, start)].decode()

    sections = {string(buf(rows[names]), r[0]): r for r in rows}
    for k in (".text", ".data", ".rela.text", ".rela.data", ".rela.dyn"):
        require(k in sections, "missing " + k)
    require(not any(r[2] & 4 and r[5] and r != sections[".text"] for r in rows),
            "extra executable code")
    strings = buf(sections[".strtab"])
    wanted = {symbol, "__start_rodata", "__end_rodata"}
    if root:
        wanted.add("sha256")
    symbols = {}
    for sym in struct.iter_unpack("<IBBHQQ", buf(sections[".symtab"])):
        name = string(strings, sym[0])
        if name in wanted:
            require(name not in symbols, "duplicate symbol " + name)
            symbols[name] = sym[4]
    require(wanted == symbols.keys(), "missing payload symbol")
    entries = {symbols[symbol]: symbol}
    if root:
        require(symbols["sha256"] not in entries, "invalid Linux digest")
        entries[symbols["sha256"]] = "linxnu_root_digest"
    text, data = sections[".text"], sections[".data"]
    for entry in entries:
        require(text[3] <= entry < text[3] + text[5] and not entry % 4, "invalid entry point")
    require(data[3] <= symbols["__start_rodata"] < symbols["__end_rodata"] <= data[3] + data[5],
            "invalid Linux read-only data boundaries")
    for s in (text, data):
        require(s[3] % 16384 == 0 and s[5] % 4 == 0, "section alignment")

    def label(addr):
        for s, name in ((text,"Lcode"),(data,"Lstate")):
            if s[3] <= addr <= s[3]+s[5]:
                return name, addr-s[3]
        raise ValueError(f"target outside payload 0x{addr:x}")

    def relocs(section):
        for pc, info, a in struct.iter_unpack("<QQq",buf(sections[section])):
            yield pc, info & 0xffffffff, a

    code_refs = {}
    for pc, kind, _ in relocs(".rela.text"):
        # ADD, LD/ST low12, B, BL and GOT load, all resolved by GNU ld.
        if kind in (277,278,282,283,284,285,286,299,312):
            continue
        require(kind in (275,311),f"unexpected text relocation {kind}")
        insn, = at("I",text[4]+pc-text[3])
        require(insn & 0x9f000000 == 0x90000000,"expected ADRP")
        imm = ((insn >> 29) & 3) | (((insn >> 5) & 0x7ffff)<<2)
        delta = (imm ^ 0x100000)-0x100000
        name, offset = label((pc & ~4095) + delta*4096)
        code_refs[pc] = (4,f"adrp x{insn & 31}, {name}@PAGE+{offset}")

    pointers = {}
    for pc, kind, addr in relocs(".rela.dyn"):
        require(kind==1027 and data[3]<=pc<=data[3]+data[5]-8,
                f"unexpected dynamic relocation {kind} at {pc:x}")
        name, offset = label(addr)
        pointers[pc] = (8,f".quad {name}+{offset}")
    for pc, kind, _ in relocs(".rela.data"):
        require(kind==257 and pc in pointers, f"unresolved data reference {pc:x}")

    def write_section(s, refs):
        body = buf(s)
        cursor = 0
        exports = entries if s == text else {}
        for pc in sorted(set(refs) | {s[3]+s[5]} | set(exports)):
            end = pc-s[3]
            require(cursor <= end <= len(body) and end%4==0,"invalid relocation site")
            for i in range(cursor,end,64):
                words = struct.iter_unpack("<I",body[i:min(i+64,end)])
                print(".long "+",".join(hex(x) for x, in words),file=out)
            cursor=end
            if pc in exports:
                print(f".globl _{exports[pc]}\n_{exports[pc]}:",file=out)
            if pc in refs:
                size, directive=refs[pc]
                print(directive,file=out)
                cursor+=size

    print(".text\n.p2align 14\nLcode:",file=out)
    write_section(text,code_refs)
    print(".data\n.p2align 14\nLstate:",file=out)
    write_section(data,pointers)
    print(f"Rebased {len(code_refs)} page references and {len(pointers)} data pointers")


if __name__ == "__main__":
    require(sys.argv[3:] in ([], ["--volume"], ["--root"]), "unknown build target")
    with open(sys.argv[2],"w") as output:
        emit(Path(sys.argv[1]).read_bytes(), output, "linxnu_volume" if len(sys.argv) == 4 else "linxnu_run",
             sys.argv[3:] == ["--root"])
