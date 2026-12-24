import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
from distro import Image, PAGE, digest, emit_images, index_registers, require, rounded

PROGRAMS = {
    "weston": ("99398364234d319aed235db907ba51d6920a31fb2de5859a8d3eede423017299", 2),
    "musl": ("42fb025bc758b76e60e7b3b0fcdcfab93b6ba1694b363244c2e8e6f51847e28c", 78),
    "client": ("b1a0f560b02802dcdac26811fcd726638590ae3af369d1367c1c3a1c1dc3c596", 0),
    "ffi": ("82fa271f89dfa18bdf306929c1df4d68be932ce26f21c6132f97da66be86cb19", 7),
}
INDEX = "daba22a57b2701630f69d642222ee1b149506861c40b64632a27abc9c8127a55"


class Library(Image):
    def metadata(self):
        require(not self.entry, "Expected a shared library")
        self.labels = {}
        self.text = "_wayland_"+self.name
        self.data = self.text+"_data"
        self.delta = "_"+self.name+"_delta" if self.linux else self.data+" - "+self.text
        super().metadata()

    def layout(self):
        displacement = self.rw[3] - self.base
        require(self.rw[2] % PAGE == displacement, "Unaligned library data")
        offset = self.rw[2] - displacement
        size = displacement + self.rw[5]
        require(960 <= self.rx[5] <= offset and rounded(size) == rounded(self.end-self.base),
                "Unsupported library layout")
        return self.rx[5], offset, size, rounded(size)


def emit(linux, out):
    data = Path("build/wayland-index.json").read_bytes()
    digest(data, INDEX, "x18 index")
    index = json.loads(data)
    images = []
    for name in PROGRAMS:
        cls = Library if name in ("client", "ffi") else Image
        images.append(cls(name, linux, index[name], PROGRAMS, "wayland"))
    emit_images(images, out)
    print(".section .rodata" if linux else ".section __TEXT,__const", file=out)
    print(".p2align 3\n.globl _wayland_layout\n_wayland_layout:", file=out)
    for lib in images[2:]:
        print(".quad "+",".join(map(str, lib.layout())), file=out)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--index":
        Path(sys.argv[2]).write_bytes(index_registers(PROGRAMS, "wayland", INDEX))
    elif len(sys.argv) in (2, 3) and sys.argv[2:] in ([], ["--linux"]):
        with open(sys.argv[1], "w") as out:
            emit("--linux" in sys.argv[2:], out)
    else:
        raise SystemExit("Expected --index output or output [--linux]")
