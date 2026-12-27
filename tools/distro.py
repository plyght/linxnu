import hashlib
import json
import re
import struct
import subprocess
import sys
from collections import Counter
from pathlib import Path

PROGRAMS = {
    "busybox": ("6609fd41d610cf70e6659a176331176a9ccf2a89d5a5cc3215da9c7fcec40dfc", 84),
    "dash": ("797ab88fc9b3f83ed579f6aa9b7fd4daa6e4f7eedbf9e2cdb420f757e8e28f41", 0),
    "musl": ("42fb025bc758b76e60e7b3b0fcdcfab93b6ba1694b363244c2e8e6f51847e28c", 78),
}
INDEX = "d778f25c235d1a9bdaf48752b9f3ff10d102e7389a98fdb6531e591a8da72aab"
PAGE = 16384


def require(ok, why):
    if not ok:
        raise ValueError(why)


def digest(data, expected, what):
    require(hashlib.sha256(data).hexdigest() == expected, "unexpected " + what)


def binary(name, programs, folder):
    path = Path("build", folder, name)
    data = path.read_bytes()
    digest(data, programs[name][0], name)
    return path, data


def address(pc, op):
    imm = ((op >> 29) & 3) | (((op >> 5) & 0x7ffff) << 2)
    imm = (imm ^ 0x100000) - 0x100000
    return ((pc & ~4095) + imm * 4096) if op >> 31 else pc + imm


def uses_stack(op):
    if op & 0x3e0 != 0x3e0:
        return False
    return (op & 0x3a000000 in (0x28000000, 0x38000000) or
            op & 0x1f000000 == 0x11000000 or op & 0x1fe00000 == 0x0b200000)


def register_fields(op):
    if (op & 0x7c000000 == 0x34000000 or op & 0x1f800000 == 0x12800000 or
            op & 0x1f000000 == 0x10000000 or op & ~31 in (0xd53bd040, 0xd51bd040)):
        return (0,)
    if op & 0x1f800000 in (0x13000000, 0x12000000) or op & 0x1f000000 == 0x11000000:
        return (0, 5)
    if op & 0x1f800000 == 0x13800000 or op & 0x1f000000 in (0x0a000000, 0x0b000000):
        return (0, 5, 16)
    if op & 0x5f20fc00 == 0x1e200000:
        return (5,) if (op >> 16) & 7 in (2, 3, 7) else (0,)
    if op & 0x3e000000 == 0x0c000000:
        return (5, 16) if op & (1 << 23) else (5,)
    if op & 0x1fe00000 == 0x1a400000:
        return (5,) if op & 0x800 else (5, 16)
    if op & 0x3a000000 == 0x28000000:
        return (5,) if op & (1 << 26) else (0, 5, 10)
    if op & 0x3a000000 == 0x38000000:
        fields = (5,) if op & (1 << 26) or op & 0xffc00000 in (0xf9800000, 0xf8800000) else (0, 5)
        return fields + (16,) if op & 0x3b200c00 == 0x38200800 else fields
    if (op in (0xd63f0240, 0xd61f0240) or op & 0xbfe0fc00 in (0x0e000c00, 0x0e001c00) or
            op & 0xff3ffc00 == 0x05203800):
        return (5,)
    return (0, 5, 10, 16)


def index_registers(programs=PROGRAMS, folder="distro", expected=INDEX):
    index = {}
    for name in programs:
        path, data = binary(name, programs, folder)
        lines = subprocess.check_output(
            ["aarch64-linux-gnu-objdump", "-dz", "-M", "no-aliases", str(path)], text=True)
        pcs = []
        for line in lines.splitlines():
            m = re.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(.*)$", line)
            if not m:
                continue
            asm = m[3].split("//", 1)[0].split(" <", 1)[0].strip()
            refs = re.findall(r"\b[wx]18\b", asm)
            if not refs:
                continue
            pc, op = (int(s, 16) for s in m.groups()[:2])
            require(struct.unpack_from("<I", data, pc)[0] == op, "disassembler mismatch")
            fields = sum(((op >> n) & 31) == 18 for n in register_fields(op))
            require(fields == len(refs) and ("sp" in asm) == uses_stack(op),
                    "ambiguous platform register encoding")
            pcs.append(pc)
        index[name] = sorted(pcs)
    encoded = (json.dumps(index, sort_keys=True, separators=(",", ":")) + "\n").encode()
    digest(encoded, expected, "x18 use sites")
    return encoded


def rounded(size):
    return (size + PAGE - 1) & -PAGE


def raw(data, start, end):
    for i in range(start, end, 64):
        block = data[i:min(end, i + 64)]
        if len(block) % 4:
            yield ".byte " + ",".join(str(v) for v in block)
        else:
            yield ".long " + ",".join(hex(v) for v, in struct.iter_unpack("<I", block))


class Image:
    def __init__(self, name, linux, shadow, programs=PROGRAMS, folder="distro"):
        self.name = name
        self.linux = linux
        _, self.image = binary(name, programs, folder)
        require(self.image[:7] == b"\x7fELF\x02\x01\x01" and self.at("HH", 16) == (3, 183),
                "need ARM64 little-endian ELF PIE")
        self.entry, phoff, shoff = self.at("QQQ", 24)
        phsize, phnum, shsize, shnum, shnames = self.at("HHHHH", 54)
        require(phoff == 64 and phsize == 56 and shsize == 64, "header layout")
        self.ph = [self.at("IIQQQQQQ", phoff + i * phsize) for i in range(phnum)]
        self.rx, self.rw = [p for p in self.ph if p[0] == 1]
        self.base = self.rw[3] & -PAGE
        self.end = self.rw[3] + self.rw[6]
        require(self.rx[1:4] == (5, 0, 0) and self.rx[5] == self.rx[6] <= self.base and
                self.rw[1] == 6 and self.rw[5] <= self.rw[6], "unexpected load layout")
        require(self.entry < self.rx[5] and self.entry % 4 == 0, "invalid entry point")
        require(sum(p[0] == 7 for p in self.ph) == int(name == "libc"), "unexpected TLS segment")
        relro, = [p for p in self.ph if p[0] == 0x6474e552]
        require(relro[3] == self.rw[3] and relro[3] + relro[6] == self.base + PAGE,
                "expected one isolated RELRO page")
        rows = [self.at("IIQQQQIIQQ", shoff + i * 64) for i in range(shnum)]
        names = self.read(rows[shnames])
        self.sections = {names[r[0]:names.index(0, r[0])].decode(): r for r in rows}
        if name in ("musl", "ld"):
            self.text, self.data = "_distro_ld", "_distro_ld_data"
            self.start, self.delta = "_ash_start", "_ld_delta"
        elif name == "libc":
            self.text, self.data = "_distro_libc", "_distro_libc_data"
            self.start, self.delta = "_distro_libc_entry", "_libc_delta"
        else:
            self.text, self.data = "_ash_text", "_ash_data"
            self.start, self.delta = "_distro_entry", "_app_delta"
        if not linux:
            self.delta = self.data + " - " + self.text
        self.refs = {}
        self.labels = {self.entry: [".globl " + self.start, self.start + ":"]}
        self.adapt = []
        self.stats = Counter()
        self.metadata()
        self.instructions(set(shadow))
        syscalls, tls = {"musl": (478, 91), "ld": (52, 32), "libc": (411, 1472)}.get(name, (0, 0))
        require(self.stats["x18"] == programs[name][1], "platform register coverage")
        require(self.stats["syscalls"] == syscalls, "syscall coverage")
        require(self.stats["tls"] == tls, "thread pointer coverage")

    def at(self, fmt, offset):
        return struct.unpack_from("<" + fmt, self.image, offset)

    def read(self, row):
        return self.image[row[4]:row[4] + row[5]]

    def fix(self, pos, value):
        if not self.base <= value <= self.end:
            return
        require(pos % 8 == 0 and pos not in self.refs, "unaligned or duplicate relocation")
        self.refs[pos] = (8, f".quad {self.delta} + {value - self.base}")
        self.stats["offsets"] += 1

    def metadata(self):
        for i, ph in enumerate(self.ph):
            pos = 64 + 56 * i
            self.fix(pos + 16, ph[3])
            self.fix(pos + 24, ph[4])
            if ph[0] == 1:
                self.refs[pos + 48] = (8, f".quad {PAGE}")
        for name, fmt in ((".dynsym", "IBBHQQ"), (".rela.dyn", "QQq"), (".rela.plt", "QQq"),
                          (".dynamic", "QQ"), (".relr.dyn", "Q")):
            if name not in self.sections:
                continue
            row = self.sections[name]
            pos = row[3]
            base = None
            for item in struct.iter_unpack("<" + fmt, self.read(row)):
                if name == ".dynsym":
                    if item[3]:
                        self.fix(pos + 8, item[4])
                elif name.startswith(".rela"):
                    kind = item[1] & 0xffffffff
                    require(kind in (257, 1025, 1026, 1027, 1030, 1031, 1032), "unsupported RELA")
                    if kind == 1027:
                        self.fix(pos + 16, item[2])
                    self.fix(pos, item[0])
                elif name == ".dynamic":
                    if item[0] in (3, 25, 26):
                        self.fix(pos + 8, item[1])
                else:
                    if (item[0] & 1) == 0:
                        self.fix(pos, item[0])
                        base = item[0] + 8
                        slots = [item[0]]
                    else:
                        require(base is not None, "RELR bitmap with no starting offset")
                        slots = [base + 8 * i for i in range(63) if item[0] & (2 << i)]
                        base += 63 * 8
                    for slot in slots:
                        offset = slot - self.rw[3]
                        require(0 <= offset <= self.rw[5] - 8, "invalid RELR slot")
                        self.fix(slot, self.at("Q", self.rw[2] + offset)[0])
                pos += row[9]

    def page(self, reg, name, offset=0):
        if not self.linux and offset >= 1 << 23:
            require(name in (self.text, self.data) and offset % 4096 == 0, "invalid page base")
            pc = offset + (self.base if name == self.data else 0)
            name = f"page_{self.name}_{pc}"
            labels = self.labels.setdefault(pc, [])
            if name + ":" not in labels:
                labels.append(name + ":")
            offset = 0
        suffix = "" if self.linux else "@PAGE"
        return f"adrp x{reg}, {name}{suffix}+{offset}"

    def call(self, name):
        return "bl " + name

    def low(self, name):
        return ":lo12:" + name if self.linux else name + "@PAGEOFF"

    def byte_switch(self, pc):
        text = self.sections[".text"]
        end = text[3] + text[5]
        require(text[3] + 12 <= pc and pc + 4 <= end and pc % 4 == 0, "switch outside .text")
        cursor = pc - 4
        while cursor >= max(text[3] + 8, pc - 36):
            op = self.at("I", cursor)[0]
            if op & 31 == 18 or (op & 0xff800000 != 0x52800000 and op & 0xffe0ffe0 != 0x2a0003e0):
                break
            cursor -= 4
        require(cursor >= max(text[3] + 8, pc - 36), "missing switch base")
        start, load, add = self.at("III", cursor - 8)
        index = load & 31
        require(self.at("I", pc)[0] == 0xd61f0240 and start & 0x9f00001f == 0x10000012 and
                load & 0xffe0fc00 == 0x38606800 and index not in (18, 31) and
                add == (0x8b000a52 | index << 16), "unsupported indirect branch through x18")
        base = address(cursor - 8, start)
        require(base % 4 == 0 and text[3] <= base and base + 1024 <= end, "switch targets outside .text")
        self.stats["byte_switches"] += 1
        require(self.stats["byte_switches"] <= 64, "too many indirect byte switches")
        label = f"Lswitch_{self.name}_{pc}"
        seq = ["stp x9,x10,[sp,#-16]!", self.page(9, "Lshadow"), f"ldr x9,[x9,{self.low('Lshadow')}]",
               self.page(10, self.text, base & -4096), "sub x9,x9,x10", f"sub x9,x9,#{base % 4096}",
               "lsr x10,x9,#10", f"cbnz x10,{label}_invalid", f"tbnz x9,#0,{label}_invalid",
               f"tbnz x9,#1,{label}_invalid"]

        def branch(offset, bit):
            if bit < 2:
                seq.extend(["ldp x9,x10,[sp],#16", f"b {self.text}+{base + offset}"])
                return
            target = offset + (1 << bit)
            seq.append(f"tbnz x9,#{bit},{label}_{target}")
            branch(offset, bit - 1)
            seq.append(f"{label}_{target}:")
            branch(target, bit - 1)

        branch(0, 9)
        return [*seq, label + "_invalid:", "brk #0"]

    def shadow(self, pc, op):
        shifts = register_fields(op)
        blocked = {(op >> i) & 31 for i in (0, 5, 10, 16)}
        a, b, c, d = [r for r in range(9, 18) if r not in blocked][:4]
        low = self.low("Lshadow")
        if op == 0xd63f0240:
            return [self.page(30, "Lshadow"), f"ldr x30,[x30,{low}]", "blr x30"]
        if op == 0xd61f0240:
            return self.byte_switch(pc)
        stack = uses_stack(op)
        size = 48 if stack else 16
        setup = [f"stp x{a},x{b},[sp,#-{size}]!", self.page(a, "Lshadow"), f"ldr x{b},[x{a},{low}]"]
        restore = f"ldp x{a},x{b},[sp],#16"
        if op & 0x1f000000 == 0x10000000:
            target = address(pc, op)
            if self.base <= target < self.end:
                source, offset = self.data, target - self.base
            else:
                require(0 <= target < self.rx[5], "unsupported platform register target")
                source, offset = self.text, target
            instr = self.page(b, source, offset & -4096)
            if offset % 4096:
                instr += f"\nadd x{b},x{b},#{offset % 4096}"
        elif op & 0x7c00001f == 0x34000012:
            test_bit = bool(op & 0x02000000)
            sign = 1 << (13 if test_bit else 18)
            target = pc + ((((op >> 5) & (2 * sign - 1)) ^ sign) - sign) * 4
            require(0 <= target < self.rx[5], "invalid test branch")
            label = f"Ltake_{self.name}_{pc}"
            branch = ("tb" if test_bit else "cb") + ("nz" if op & 0x01000000 else "z")
            branch += (" x" if op >> 31 else " w") + str(b) + ","
            if test_bit:
                branch += f"#{((op >> 19) & 31) + 32 * (op >> 31)},"
            branch += label
            return setup + [branch, restore, f"b Lresume_{self.name}_{pc}", label + ":", restore,
                            f"b {self.text}+{target}"]
        else:
            for shift in shifts:
                if (op >> shift) & 31 == 18:
                    op += (b - 18) << shift
            if stack:
                setup.extend([f"stp x{c},x{d},[sp,#16]", f"add x{c},sp,#{size}"])
                if op & 0x3a000000 == 0x28000000:
                    require(op & 0x01800000 == 0x01000000 or
                            op & ~0x7fff == 0xa9bf0000 or op & ~0x7fff == 0xa8c10000,
                            "unsupported pair stack update")
                if op & 0x1fe0001f == 0x0b20001f and not op & (1 << 29):
                    op = (op & ~31) | c
                op = (op & ~0x3e0) | (c << 5)
                restore = (f"mov x{d},sp\nmov sp,x{c}\nldp x{a},x{b},[x{d}]\n"
                           f"ldp x{c},x{d},[x{d},#16]")
            instr = f".long {op:#x}"
        return setup + [instr, f"str x{b},[x{a},{low}]", restore]

    def adapt_site(self, pc, commands):
        site = f"Lsite_{self.name}_{pc}"
        resume = f"Lresume_{self.name}_{pc}"
        self.refs[pc] = (4, f"b {site}")
        self.labels.setdefault(pc + 4, []).append(resume + ":")
        self.adapt += [site+":", *commands, f"b {resume}"]

    def instructions(self, shadow):
        for row in self.sections.values():
            if row[2] & 4:
                require(row[3] == row[4] and row[3] + row[5] <= self.rx[5], "unexpected code layout")
                for pc in range(row[3], row[3] + row[5], 4):
                    self.instruction(pc, self.at("I", pc)[0], shadow)

    def instruction(self, pc, op, shadow):
        if pc in shadow:
            self.stats["x18"] += 1
            if op & ~31 in (0xd53bd040, 0xd51bd040):
                self.stats["tls"] += 1
                src, dst = ("Ltls", "Lshadow") if op & ~31 == 0xd53bd040 else ("Lshadow", "Ltls")
                self.adapt_site(pc, ["stp x9,x10,[sp,#-16]!", self.page(9, src),
                                     f"ldr x10,[x9,{self.low(src)}]", self.page(9, dst),
                                     f"str x10,[x9,{self.low(dst)}]", "ldp x9,x10,[sp],#16"])
            else:
                self.adapt_site(pc, self.shadow(pc, op))
        elif op & 0xffe0001f == 0xd4000001:
            require(op == 0xd4000001, "unknown SVC")
            self.stats["syscalls"] += 1
            self.adapt_site(pc, ["str x30,[sp,#-16]!", self.call("_ash_service"), "ldr x30,[sp],#16"])
        elif op & ~31 in (0xd53bd040, 0xd51bd040):
            reg = op & 31
            low = self.low("Ltls")
            require(reg < 31, "reserved TLS operand")
            if op & ~31 == 0xd53bd040:
                commands = [self.page(reg, "Ltls"), f"ldr x{reg},[x{reg},{low}]"]
            else:
                require(reg in (0, 20), "unexpected thread pointer source")
                commands = ["str x9,[sp,#-16]!", self.page(9, "Ltls"), f"str x{reg},[x9,{low}]",
                            "ldr x9,[sp],#16"]
            self.stats["tls"] += 1
            self.adapt_site(pc, commands)
        elif op & 0x1f000000 == 0x10000000:
            dest = address(pc, op)
            if self.base <= dest < self.end:
                reg = op & 31
                require(reg < 31, "reserved address operand")
                page = self.page(reg, self.data, (dest - self.base) & -4096)
                if dest % 4096:
                    self.adapt_site(pc, [page, f"add x{reg},x{reg},#{dest % 4096}"])
                else:
                    self.refs[pc] = (4, page)
                self.stats["pages"] += 1
            else:
                require(0 <= dest < self.rx[5], "address outside image")

    def emit(self, data=False, backing=None):
        label = self.data if data else self.text
        bias = self.base if data else 0
        if data:
            b = bytearray(rounded(self.end) - self.base)
            off = self.rw[3] - bias
            b[off:off + self.rw[5]] = self.image[self.rw[2]:self.rw[2] + self.rw[5]]
        else:
            b = self.image[:self.rx[5]]
        yield f".p2align 14\n.globl {label}\n{label}:"
        if backing is not None:
            backing.write_bytes(b)

        def span(start, end):
            if backing is not None and end - start >= 256:
                yield f'.incbin "{backing}",{start},{end - start}'
            else:
                yield from raw(b, start, end)

        cursor = 0
        for pc in sorted(self.refs.keys() | self.labels.keys()):
            pos = pc - bias
            if not 0 <= pos < len(b):
                continue
            require(cursor <= pos, "overlapping site")
            yield from span(cursor, pos)
            yield from self.labels.get(pc, [])
            cursor = pos
            if pc in self.refs:
                n, instruction = self.refs[pc]
                yield instruction
                cursor += n
        yield from span(cursor, len(b))


def emit_images(objects, out, adjacent=False):
    if adjacent:
        section = '.section .linxnu,"ax",%progbits' if objects[0].linux else '.section __TEXT,__const'
        print(section, file=out)
    else:
        print(".text", file=out)
    for obj in objects:
        print(obj.name, dict(obj.stats))
        for line in obj.emit():
            print(line, file=out)
        if adjacent:
            print(".p2align 2", file=out)
            for command in obj.adapt:
                print(command, file=out)
    print(".globl _ash_text_end\n_ash_text_end:\n.p2align 2", file=out)
    for obj in (() if adjacent else objects):
        for command in obj.adapt:
            print(command, file=out)
    print(".data", file=out)
    for obj in objects:
        for line in obj.emit(data=True):
            print(line, file=out)
    print(".globl _ash_data_end\n_ash_data_end:\n.globl _distro_context\n_distro_context:\nLtls:\n.quad 0\nLshadow:\n.quad 0", file=out)


def emit(name, linux, out, programs=PROGRAMS, folder="distro",
         path=Path("build/distro-index.json"), checksum=INDEX):
    data = path.read_bytes()
    digest(data, checksum, "x18 index")
    index = json.loads(data)
    app = Image(name, linux, index[name], programs, folder)
    loader = Image("musl", linux, index["musl"], programs, folder)
    code = app.sections[".text"]
    app.labels.setdefault(code[3], []).extend([".globl _app_code_begin", "_app_code_begin:"])
    app.labels.setdefault(code[3] + code[5], []).extend([".globl _app_code_end", "_app_code_end:"])
    emit_images((app, loader), out)


if __name__ == "__main__":
    require(len(sys.argv) in (3, 4) and sys.argv[3:] in ([], ["--linux"]), "invalid arguments")
    if sys.argv[1] == "--index":
        Path(sys.argv[2]).write_bytes(index_registers())
        raise SystemExit(0)
    require(sys.argv[1] in ("busybox", "dash"), "unsupported package")
    with open(sys.argv[2], "w") as out:
        emit(sys.argv[1], "--linux" in sys.argv[3:], out)
