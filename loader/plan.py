import json
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from catalog import ELFS, ROOT
from elf import closure, load, require

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import distro

INDEX = "887908b89633e1264c7f302b0792d75701595c9c577ebe69ec6e2115a24b423c"
INDEX_PATH = Path("build/arch-index.json")


def annotations(elf, path):
    path.write_bytes(elf.data)
    lines = subprocess.check_output(
        ["aarch64-linux-gnu-objdump", "-dz", "-M", "no-aliases", str(path)], text=True)
    shadow = []
    calls = tls = words = 0
    for line in lines.splitlines():
        item = re.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(.*)$", line)
        if not item:
            continue
        asm = item[3].split("//", 1)[0].split(" <", 1)[0].strip()
        pc, op = int(item[1], 16), int(item[2], 16)
        require(elf.at("I", pc)[0] == op, "disassembler mismatch")
        words += 1
        refs = re.findall(r"\b[wx]18\b", asm)
        if refs:
            fields = [n for n in distro.register_fields(op) if (op >> n) & 31 == 18]
            stack = distro.stack_pair(op) or distro.stack_single(op) or distro.stack_add(op)
            require(len(fields) == len(refs) and ("sp" in asm) == stack and
                    op & 0xfe000000 != 0xd6000000 and op & 0x9f000000 != 0x10000000,
                    "unsupported platform register operation " + asm)
            shadow.append(pc)
        if "tpidr_el0" in asm:
            tls += 1
        if asm.startswith("svc"):
            calls += 1
    require(words * 4 == sum(r[5] for r in elf.sections.values() if r[2] & 4), "incomplete disassembly")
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
        self.image = elf.data
        self.sections, self.ph = elf.sections, elf.ph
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
        layout = (len(elf.data), elf.rx[5], elf.rw[2], elf.rw[3] - elf.base,
                  elf.rw[5], elf.rw[6], elf.relro)
        print(f".quad {self.text} - _ash_text, {self.data} - _ash_data", file=out)
        print(".quad " + ",".join(map(str, layout)), file=out)
        print(f'.asciz "{elf.name}"\n.space {63 - len(elf.name)}', file=out)


def build(program, linux):
    encoded = INDEX_PATH.read_bytes()
    distro.digest(encoded, INDEX, "Arch operand index")
    index = json.loads(encoded)
    return [LinkedImage(elf, i, linux, index[elf.name]) for i, elf in enumerate(closure(program))]


def emit(objects, linux, out):
    distro.emit_images(objects, out)
    print(".section .rodata" if linux else ".section __TEXT,__const", file=out)
    print(".p2align 3\n.globl _glibc_count\n_glibc_count:", file=out)
    print(".quad", len(objects), file=out)
    print(".globl _glibc_layout\n_glibc_layout:", file=out)
    for obj in objects:
        obj.descriptor(out)
    print(f'.globl _glibc_program\n_glibc_program:\n.asciz "/usr/bin/{objects[0].elf.name}"', file=out)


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
