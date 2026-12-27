import json
import sys
from pathlib import Path

import desktop
import fetch
import modules
import plan
from catalog import PACKAGES
from desktop_packages import DESKTOP, WAYLAND_SERVER
from elf import require

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wayland"))
import render

PACKAGE = "extra/wayland-1.26.0-1-aarch64.pkg.tar.xz"
WINDOW = Path("usr/lib/libwayland-egl.so.1")
MEMBER = "usr/lib/libwayland-egl.so.1.26.0"
DIGEST = "40f8c72ba7675193d014946dcee8da6f33b904667c22e1fefe8ca3cfc0d3dc4f"
ROOT = Path("build/wayland-window-lib")
CLIENT = Path("usr/lib/libwayland-client.so.0")
EGL = Path("usr/lib/libEGL.so.1")


def window():
    package = DESKTOP[PACKAGE]
    entry = (MEMBER, WINDOW.name, DIGEST)
    fetch.fetch({fetch.KEYRING: PACKAGES[fetch.KEYRING],
                 PACKAGE: (package["sha256"], package["signature_sha256"], entry)}, ROOT)


def connect(egl):
    sites = [addr for name, index, addr in render.symbols(egl) if index and name == "eglGetProcAddress"]
    require(len(sites) == 1, "unexpected EGL exports")
    addr, = sites
    require(egl.at("III", addr) == (0xa9ba7bfd, 0x910003fd, 0xa90153f3) and
            not any(addr + i in egl.refs for i in range(12)), "unexpected EGL entry")
    symbol = "lx_egl_resolve" if egl.linux else "_lx_egl_resolve"
    egl.refs[addr] = (12, "\n".join([egl.page(16, symbol), f"add x16,x16,{egl.low(symbol)}", "br x16"]))


def graph():
    images = desktop.graph("niri")
    entries = [WAYLAND_SERVER, CLIENT, WINDOW, EGL, Path("usr/lib/libwayland-cursor.so.0")]
    paths = modules.extend(images, entries, [(desktop.ROOT, desktop.ELFS), (ROOT, {WINDOW: DIGEST})])
    return images, paths


def output_rate(niri):
    symbol = "_lx_mode_millihertz"
    sites = (
        (0xb22e1c, 9, (0xb90257e9, 0x5280002b, 0xb9024beb)),
        (0xb22f18, 11, (0x52800033, 0xb90002eb, 0x390022f3)),
        (0xb1d418, 8, (0x528ecf16, 0x910033e1, 0x2902a3f7)),
    )
    for pc, reg, following in sites:
        require(niri.elf.name == "niri" and pc + 16 <= niri.rx[5] and pc not in niri.refs and
                niri.at("4I", pc) == (0x52800000 | (60000 << 5) | reg, *following),
                "unexpected Niri winit output mode")
        niri.adapt_site(pc, [niri.page(reg, symbol), f"ldr w{reg},[x{reg},{niri.low(symbol)}]"])
    ipc = 0xb1d50c
    require(ipc + 8 <= niri.rx[5] and ipc not in niri.refs and
            niri.at("4I", ipc - 8) == (0x790009aa, 0x1a8bb18a, 0x79000daa, 0x385e812a),
            "unexpected Niri IPC mode update")
    niri.adapt_site(ipc, ["strh w10,[x13,#6]", "ldr w10,[sp,#24]", "str w10,[x13]"])


def build(linux):
    window()
    encoded = desktop.INDEX_PATH.read_bytes()
    plan.distro.digest(encoded, desktop.INDEX, "desktop operand index")
    index = json.loads(encoded)
    index[WINDOW.name] = ([], 0, 0)
    images, paths = graph()
    folder = Path("build/objects-winit")
    folder.mkdir(exist_ok=True)
    objects = [desktop.DesktopImage(e, i, linux, index[e.name], folder) for i, e in enumerate(images)]
    names = {o.elf.name: o for o in objects}
    output_rate(objects[0])
    render.export_client(names[CLIENT.name])
    libc = names["libc.so.6"]
    calls = {"memfd_create", "ftruncate", "mmap", "munmap", "close"}
    for name, index, address in render.symbols(libc):
        if name not in calls or not index:
            continue
        require(0 < address < libc.rx[5], "invalid file service entry")
        label = "_lx_guest_" + name
        libc.labels.setdefault(address, []).extend([".globl " + label, label + ":"])
        calls.remove(name)
    require(not calls, "missing file services")
    connect(names[EGL.name])
    with Path("build/winit.s").open("w") as out:
        plan.emit(objects, linux, out, adjacent=True)
        plan.emit_paths(paths, out)
    if linux:
        print(" ".join(f"-Wl,--defsym,{o.delta}={o.data}-{o.text}" for o in objects))


if __name__ == "__main__":
    require(sys.argv[1:] in ([], ["--linux"]), "invalid arguments")
    build("--linux" in sys.argv)
