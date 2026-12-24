import io
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from elf import ELFS, ROOT, Elf, load, require
import plan

PARTS = Path("build/thread-fixture")
GUEST = Path("build/thread-guest.elf")
LIBRARIES = ("ld-linux-aarch64.so.1", "libc.so.6")


class ThreadImage(plan.LinkedImage):
    def page(self, reg, name, offset=0):
        if name not in ("Ltls", "Lshadow"):
            return super().page(reg, name, offset)
        require(not offset, "unexpected TLS offset")
        seq = ["stp x0,x30,[sp,#-16]!", "bl _thread_resolve"]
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


def prepare():
    require(GUEST.is_file() and not GUEST.is_symlink() and GUEST.stat().st_size <= 1 << 20,
            "expected project thread fixture")
    app = Elf("thread-guest", GUEST.read_bytes())
    require(app.interp and Path(app.interp).name == LIBRARIES[0]
            and app.needed in (["libc.so.6"], ["libc.so.6", "ld-linux-aarch64.so.1"])
            and app.phdr(7), "unexpected thread fixture dependencies or TLS")
    with tempfile.TemporaryDirectory(dir=GUEST.parent) as folder:
        notes = plan.annotations(app, Path(folder, "guest.elf"))
    require(len(notes[0]) >= 2 and notes[1] >= 1 and notes[2] >= 1, "missing guest register probes")
    PARTS.mkdir(exist_ok=True)
    for linux in (True, False):
        obj = ThreadImage(app, 0, linux, notes)
        prefix = "arm" if linux else "mac"
        descriptor = io.StringIO()
        obj.descriptor(descriptor)
        for part, lines in (("text", obj.emit()), ("data", obj.emit(data=True)),
                            ("adapters", obj.adapt), ("descriptor", [descriptor.getvalue().rstrip()])):
            (PARTS / f"{prefix}-{part}.s").write_text("\n".join(lines) + "\n")
    print(app.name, dict(obj.stats))


class Guest:
    name = "thread-guest"
    text, data, delta = "_ash_text", "_ash_data", "_so0_delta"

    def __init__(self, linux):
        self.elf = self
        self.prefix = "arm" if linux else "mac"
        self.adapt = self.read("adapters")
        self.stats = {"adapters": sum(line.startswith("Lsite_") for line in self.adapt)}

    def read(self, part):
        return (PARTS / f"{self.prefix}-{part}.s").read_text().splitlines()

    def emit(self, data=False):
        return self.read("data" if data else "text")

    def descriptor(self, out):
        print(*self.read("descriptor"), sep="\n", file=out)


def emit(target, linux):
    encoded = plan.INDEX_PATH.read_bytes()
    plan.distro.digest(encoded, plan.INDEX, "Arch operand index")
    index = json.loads(encoded)
    objects = [Guest(linux)]
    for i, name in enumerate(LIBRARIES, 1):
        key = Path("usr/lib", name)
        obj = load(ROOT / key, ELFS[key])
        require(set(obj.needed) <= set(LIBRARIES), "unexpected dependency " + name)
        objects.append(ThreadImage(obj, i, linux, index[name]))
    with target.open("w") as out:
        plan.emit(objects, linux, out)
    if linux:
        print(" ".join(f"-Wl,--defsym,{o.delta}={o.data}-{o.text}" for o in objects))


if __name__ == "__main__":
    if sys.argv[1:] == ["--prepare"]:
        prepare()
    else:
        require(len(sys.argv) in (2, 3) and sys.argv[2:] in ([], ["--linux"]), "invalid arguments")
        emit(Path(sys.argv[1]), "--linux" in sys.argv)
