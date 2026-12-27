import io
import json
import struct
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from elf import ELFS, ROOT, Elf, load, require
import plan

LIBRARIES = ("ld-linux-aarch64.so.1", "libc.so.6")


class ThreadImage(plan.LinkedImage):
    def page(self, reg, name, offset=0):
        if name not in ("Ltls", "Lshadow"):
            return super().page(reg, name, offset)
        require(not offset, "unexpected TLS offset")
        seq = ["stp x0,x30,[sp,#-16]!", self.call("_thread_resolve")]
        if reg == 0:
            seq += ["ldr x30,[sp,#8]", "add sp,sp,#16"]
        elif reg == 30:
            seq += ["mov x30,x0", "ldr x0,[sp],#16"]
        else:
            seq += [f"mov x{reg},x0", "ldp x0,x30,[sp],#16"]
        return "\n".join(seq)

    def low(self, name):
        if name == "Ltls":
            return "#0"
        if name == "Lshadow":
            return "#8"
        return super().low(name)


def check_switch(obj, sites):
    branches = [site for site in sites if obj.at("I", site)[0] == 0xd61f0240]
    require(obj.stats["byte_switches"] == len(branches) == 2, "missing indirect switch coverage")
    original = obj.image
    for pc in branches:
        distance = 12 if obj.at("I", pc - 4)[0] == 0x8b010a52 else 20
        start = obj.at("I", pc - distance)[0]
        invalid = [(offset, 0xd503201f) for offset in range(0, distance + 1, 4)]
        invalid.extend(((distance, start ^ (1 << 29)), (distance, 0x10800012)))
        for offset, op in invalid:
            obj.image = bytearray(original)
            struct.pack_into("<I", obj.image, pc - offset, op)
            try:
                obj.byte_switch(pc)
            except ValueError:
                continue
            raise ValueError("invalid switch pattern accepted")
        obj.image = original


def prepare(kind):
    guest = Path("build", f"{kind}-guest.elf")
    parts = Path("build", f"{kind}-fixture")
    require(guest.is_file() and not guest.is_symlink() and guest.stat().st_size <= 1 << 20,
            "expected project thread fixture")
    app = Elf(f"{kind}-guest", guest.read_bytes())
    require(app.interp and Path(app.interp).name == LIBRARIES[0]
            and app.needed in (["libc.so.6"], ["libc.so.6", "ld-linux-aarch64.so.1"])
            and app.phdr(7), "unexpected thread fixture dependencies or TLS")
    with tempfile.TemporaryDirectory(dir=guest.parent) as folder:
        notes = plan.annotations(app, Path(folder, "guest.elf"))
    require(len(notes[0]) >= 2 and notes[1] >= 1 and notes[2] >= 1, "missing guest register probes")
    parts.mkdir(exist_ok=True)
    for linux in (True, False):
        obj = ThreadImage(app, 0, linux, notes)
        if kind == "thread":
            check_switch(obj, notes[0])
        prefix = "arm" if linux else "mac"
        descriptor = io.StringIO()
        obj.descriptor(descriptor)
        for part, lines in (("text", obj.emit()), ("data", obj.emit(data=True)),
                            ("adapters", obj.adapt), ("descriptor", [descriptor.getvalue().rstrip()])):
            (parts / f"{prefix}-{part}.s").write_text("\n".join(lines) + "\n")
    print(app.name, dict(obj.stats))


class Guest:
    text, data, delta = "_ash_text", "_ash_data", "_so0_delta"

    def __init__(self, linux, kind):
        self.parts = Path("build", f"{kind}-fixture")
        self.name = f"{kind}-guest"
        self.elf = self
        self.prefix = "arm" if linux else "mac"
        self.adapt = self.read("adapters")
        self.stats = {"adapters": sum(line.startswith("Lsite_") for line in self.adapt)}

    def read(self, part):
        return (self.parts / f"{self.prefix}-{part}.s").read_text().splitlines()

    def emit(self, data=False):
        return self.read("data" if data else "text")

    def descriptor(self, out):
        print(*self.read("descriptor"), sep="\n", file=out)


def emit(target, linux, kind):
    encoded = plan.INDEX_PATH.read_bytes()
    plan.distro.digest(encoded, plan.INDEX, "Arch operand index")
    index = json.loads(encoded)
    objects = [Guest(linux, kind)]
    libraries = LIBRARIES + (("libm.so.6",) if kind == "events" else ())
    for i, name in enumerate(libraries, 1):
        key = Path("usr/lib", name)
        obj = load(ROOT / key, ELFS[key])
        require(set(obj.needed) <= set(LIBRARIES), "unexpected dependency " + name)
        objects.append(ThreadImage(obj, i, linux, index[name]))
    with target.open("w") as out:
        plan.emit(objects, linux, out)
        if kind == "events":
            plan.emit_paths([""] * (len(objects) - 1) + ["/usr/lib/libm.so.6"], out)
    if linux:
        print(" ".join(f"-Wl,--defsym,{o.delta}={o.data}-{o.text}" for o in objects))


if __name__ == "__main__":
    kind = "events" if sys.argv[1:2] == ["--events"] else "thread"
    args = sys.argv[2:] if kind == "events" else sys.argv[1:]
    if args == ["--prepare"]:
        prepare(kind)
    else:
        require(len(args) in (1, 2) and args[1:] in ([], ["--linux"]), "invalid arguments")
        emit(Path(args[0]), "--linux" in args, kind)
