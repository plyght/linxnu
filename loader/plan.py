import hashlib
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from catalog import ELFS, ROOT
from elf import closure, load, require

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import distro

INDEX = "e2356d16869fa91a16e9b026e52289f62ba263fb8a3c6a6f35aa27b820777f31"
INDEX_PATH = Path("build/arch-index.json")


def llvm_objdump():
    if sys.platform == "darwin":
        return ["xcrun", "llvm-objdump"]
    tool = shutil.which("llvm-objdump")
    return [tool] if tool else []


def annotations(elf, path=None, *, embedded_data=False):
    gnu = shutil.which("aarch64-linux-gnu-objdump")
    llvm = llvm_objdump()
    if llvm and (path is None or not gnu):
        command = [*llvm, "-dz", "-M", "no-aliases", "-"]
        source = subprocess.PIPE
    else:
        require(gnu, "Need llvm-objdump or aarch64-linux-gnu-objdump")
        if path is None:
            with tempfile.TemporaryDirectory() as work:
                return annotations(elf, Path(work, "verified.elf"), embedded_data=embedded_data)
        path.write_bytes(elf.data)
        command = [gnu, "-dz", "-M", "no-aliases", str(path)]
        source = None
    with subprocess.Popen(command, stdin=source, stdout=subprocess.PIPE) as proc:
        if proc.stdin is not None:
            with proc.stdin:
                proc.stdin.write(elf.data)
        result = read_annotations(elf, proc.stdout, embedded_data=embedded_data)
        require(proc.wait() == 0, "disassembly failed")
        return result


def read_annotations(elf, lines, *, embedded_data=False):
    constants = ()
    if (elf.name == "libnettle.so.9" and hashlib.sha256(elf.data).hexdigest() ==
            "1f106fa9c0d264fcbb7384f8a0e045b7e6e88534c3c77f9c3d721f79a5dcb4ab"):
        constants = (0x18960, 0x18964, 0x37d80, 0x37d84, 0x380d0, 0x380d4)
    sections = {r[3]: (r[4] - r[3], r[3] + r[5]) for r in elf.sections.values() if r[2] & 4 and r[5]}
    count = sum(r[5] for r in elf.sections.values() if r[2] & 4)
    shadow = []
    calls = tls = words = 0
    cursor = end = shift = 0
    pattern = re.compile(rb"^\s*([0-9a-f]+):\s+([0-9a-f]{8}|(?:[0-9a-f]{2}\s+){3}[0-9a-f]{2})\s+(.*)$")
    for line in lines:
        item = pattern.match(line)
        if not item:
            continue
        pc = int(item[1], 16)
        raw = item[2]
        op = int(raw, 16) if len(raw) == 8 else int.from_bytes(bytes.fromhex(raw.decode("ascii")), "little")
        if cursor == end:
            require(pc in sections, "unknown disassembly section")
            cursor = pc
            shift, end = sections.pop(pc)
        require(cursor == pc and struct.unpack_from("<I", elf.data, pc + shift)[0] == op,
                "disassembler mismatch")
        cursor += 4
        words += 1
        instruction = item[3].lower()
        require(embedded_data or pc + shift in constants or
                not instruction.startswith((b"<unknown>", b".inst", b".word")),
                "unknown disassembled instruction")
        call = op & 0xffe0001f == 0xd4000001
        thread = op & ~31 in (0xd53bd040, 0xd51bd040)
        if (not call and not thread and b"x18" not in instruction and b"w18" not in instruction and
                b"tpidr_el0" not in instruction and b"svc" not in instruction):
            continue
        asm = instruction.split(b"//", 1)[0].split(b" <", 1)[0].strip().decode("ascii")
        require(call == asm.startswith("svc") and thread == ("tpidr_el0" in asm), "disassembly operand mismatch")
        refs = re.findall(r"\b[wx]18\b", asm)
        if refs:
            fields = [n for n in distro.register_fields(op) if (op >> n) & 31 == 18]
            stack = distro.uses_stack(op)
            require(len(fields) == len(refs) and ("sp" in asm) == stack and
                    (op & 0xfe000000 != 0xd6000000 or op in (0xd63f0240, 0xd61f0240)),
                    "unsupported platform register operation " + asm)
            shadow.append(pc)
        tls += thread
        calls += call
    require(not sections and cursor == end and words * 4 == count, "incomplete disassembly")
    return sorted(shadow), calls, tls


def index_bytes():
    with tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp:
        path = Path(tmp, "verified.elf")
        entries = {p.name: annotations(load(ROOT / p, expected), path) for p, expected in ELFS.items()}
    encoded = (json.dumps(entries, sort_keys=True, separators=(",", ":")) + "\n").encode()
    distro.digest(encoded, INDEX, "Arch operand index")
    return encoded


class LinkedImage(distro.Image):
    def __init__(self, elf, ordinal, linux, annotations):
        self.elf = elf
        self.name = f"img{ordinal}"
        self.linux = linux
        self.image, self.sections = elf.prepared()
        self.ph = elf.headers
        self.rx, self.rw = elf.rx, elf.rw
        self.entry, self.base, self.end = elf.entry, elf.base, elf.end
        if ordinal == 0:
            self.text, self.data, self.start = "_ash_text", "_ash_data", "_distro_entry"
        elif ordinal == 1:
            self.text, self.data, self.start = "_distro_ld", "_distro_ld_data", "_ash_start"
        else:
            self.text, self.data, self.start = f"_so{ordinal}_text", f"_so{ordinal}_data", None
        self.delta = f"_so{ordinal}_delta" if linux else self.data + " - " + self.text
        self.refs = {}
        self.labels = {self.entry: [".globl " + self.start, self.start + ":"]} if self.start else {}
        if ordinal == 0:
            code = self.sections[".text"]
            self.labels.setdefault(code[3], []).extend([".globl _app_code_begin", "_app_code_begin:"])
            self.labels.setdefault(code[3] + code[5], []).extend([".globl _app_code_end", "_app_code_end:"])
        self.adapt = []
        self.stats = Counter()
        sites, calls, tls = annotations
        self.metadata()
        self.instructions(set(sites))
        require(self.stats["x18"] == len(sites) and self.stats["syscalls"] == calls and
                self.stats["tls"] == tls, "incomplete adaptation of " + elf.name)

    def descriptor(self, out):
        elf = self.elf
        layout = (len(self.image), elf.rx[5], elf.rw[2], elf.rw[3] - elf.base,
                  elf.rw[5], elf.rw[6], elf.relro)
        print(f".quad {self.text} - _ash_text, {self.data} - _ash_data", file=out)
        print(".quad " + ",".join(map(str, layout)), file=out)
        print(f'.asciz "{elf.name}"\n.space {63 - len(elf.name)}', file=out)


def build(program, linux):
    encoded = INDEX_PATH.read_bytes()
    distro.digest(encoded, INDEX, "Arch operand index")
    index = json.loads(encoded)
    return [LinkedImage(elf, i, linux, index[elf.name]) for i, elf in enumerate(closure(program))]


def emit(objects, linux, out, adjacent=False):
    distro.emit_images(objects, out, adjacent)
    print(".section .rodata" if linux else ".section __TEXT,__const", file=out)
    print(".p2align 3\n.globl _glibc_count\n_glibc_count:", file=out)
    print(".quad", len(objects), file=out)
    print(".globl _glibc_layout\n_glibc_layout:", file=out)
    for obj in objects:
        obj.descriptor(out)
    print(f'.globl _glibc_program\n_glibc_program:\n.asciz "/usr/bin/{objects[0].elf.name}"', file=out)


def emit_paths(paths, out):
    initial = next(i for i, path in enumerate(paths) if path)
    print(".p2align 3\n.globl _glibc_initial\n_glibc_initial:\n.quad", initial, file=out)
    print(".globl _glibc_paths\n_glibc_paths:", file=out)
    for path in paths:
        require(len(path) < 96 and (not path or all(re.fullmatch(
                r"[a-zA-Z0-9_+.\-]+", p) and p not in (".", "..") for p in path.split("/")[1:])),
                "invalid module path")
        print(f'.asciz "{path}"\n.space {95 - len(path)}', file=out)


if __name__ == "__main__":
    require(len(sys.argv) in (3, 4) and sys.argv[3:] in ([], ["--linux"]), "invalid arguments")
    if sys.argv[1] == "--index":
        Path(sys.argv[2]).write_bytes(index_bytes())
    else:
        linux = "--linux" in sys.argv
        objects = build(sys.argv[1], linux)
        print(" + ".join(obj.elf.name for obj in objects))
        with open(sys.argv[2], "w") as target:
            emit(objects, linux, target)
        if linux:
            print(" ".join(f"-Wl,--defsym,{o.delta}={o.data}-{o.text}" for o in objects))
