import json
import sys
import tempfile
from pathlib import Path

import plan
import unwind
from desktop_packages import ELFS, PROGRAMS, ROOT
from elf import closure, load, require

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "threads"))
from emit import ThreadImage

INDEX = "2ec1958643def34ea1871e8eaf026ff6f4d2db903a575aed2cbfd2f5022b77db"
INDEX_PATH = Path("build/desktop-index.json")


def graph(program):
    return closure(program, ROOT, ELFS, PROGRAMS)


def index_bytes():
    index = {}
    with tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp:
        target = Path(tmp, "verified.elf")
        for path, digest in sorted(ELFS.items()):
            require(path.name not in index, "ambiguous desktop library name")
            index[path.name] = plan.annotations(load(ROOT / path, digest, ROOT, ELFS), target)
    encoded = (json.dumps(index, sort_keys=True, separators=(",", ":")) + "\n").encode()
    plan.distro.digest(encoded, INDEX, "desktop operand index")
    return encoded


class DesktopImage(ThreadImage):
    def __init__(self, elf, ordinal, linux, annotations, folder):
        super().__init__(elf, ordinal, linux, annotations)
        self.folder = folder

    def call(self, name):
        return "\n".join((self.page(30, name), f"add x30,x30,{self.low(name)}", "blr x30"))

    def metadata(self):
        super().metadata()
        unwind.rebase(self)

    def emit(self, data=False):
        return super().emit(data, self.folder / (self.name + (".data" if data else ".text")))


def build(program, linux):
    encoded = INDEX_PATH.read_bytes()
    plan.distro.digest(encoded, INDEX, "desktop operand index")
    index = json.loads(encoded)
    images = graph(program)
    folder = Path("build", "objects-" + program)
    folder.mkdir(exist_ok=True)
    objects = [DesktopImage(e, i, linux, index[e.name], folder) for i, e in enumerate(images)]
    with Path("build", "desktop-" + program + ".s").open("w") as out:
        plan.emit(objects, linux, out, adjacent=True)
    print(f"{program} uses {len(objects)} verified ELF files")
    if linux:
        print(" ".join(f"-Wl,--defsym,{o.delta}={o.data}-{o.text}" for o in objects))


if __name__ == "__main__":
    if sys.argv[1:] == ["--index"]:
        INDEX_PATH.write_bytes(index_bytes())
    else:
        require(len(sys.argv) in (2, 3) and sys.argv[2:] in ([], ["--linux"]), "invalid arguments")
        build(sys.argv[1], "--linux" in sys.argv)
