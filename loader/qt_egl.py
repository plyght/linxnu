import json
import struct
import sys
import tempfile
from pathlib import Path

import assets
import desktop
import modules
import plan
import qt
import root_ui
import winit
from elf import QT_PLUGINS, require
from fetch import KEYRING, checked, members

NAME = "libqt-plugin-wayland-egl.so"
PLUGIN = QT_PLUGINS[NAME] / NAME
DIGEST = "7faeca5db18977e32d2b68258b6b12b342fdc6470d7c0891df34fcb049152977"
ARCHIVE = Path("build/qt-egl-assets.bin")
ELFS = qt.ELFS | qt.pond.ELFS | {PLUGIN: DIGEST, winit.WINDOW: winit.DIGEST}


def plugin(work, offline):
    package = assets.package(work, qt.PACKAGE, offline)
    data = members(package, [str(PLUGIN)])[str(PLUGIN)]
    require(len(data) == 133584, "unexpected Qt EGL plugin size")
    return checked(data, DIGEST, NAME)


def resources(work, offline, source):
    files = qt.resources(work, offline, source)
    checked(assets.serialize(files), qt.POND_DIGEST, "Pond assets")
    assets.package(work, KEYRING, offline)
    require(str(PLUGIN) not in files and str(winit.WINDOW) not in files, "duplicate Qt EGL asset")
    files[str(PLUGIN)] = plugin(work, offline)
    files[str(winit.WINDOW)] = root_ui.niri_files(work, offline)[winit.WINDOW]
    for path in ELFS:
        target = work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as out:
            out.write(files[str(path)])
    return files


def symbols(image):
    table = image.read(image.sections[".dynsym"])
    names = image.read(image.sections[".dynstr"])
    for pos, _, _, section, addr, _ in struct.iter_unpack("<IBBHQQ", table):
        yield names[pos:names.index(0, pos)].decode(), section, addr


def export(image, aliases):
    for name, section, addr in symbols(image):
        if not section or name not in aliases:
            continue
        require(0 < addr < image.rx[5], "unexpected Qt bootstrap export")
        label = "_lx_" + aliases.pop(name)
        image.labels.setdefault(addr, []).extend([".globl " + label, label + ":"])
    require(not aliases, "missing Qt bootstrap export")


def prepare(objects):
    images = {o.elf.name: o for o in objects}
    winit.render.export_client(images[winit.CLIENT.name])
    export(images["libc.so.6"], {name: "guest_" + name for name in
                                ("memfd_create", "fcntl", "ftruncate", "mmap", "munmap", "close")})
    export(images["libQt6Gui.so.6"], {
        "_ZN14QSurfaceFormatC1Ev": "qt_init_format",
        "_ZN14QSurfaceFormatD1Ev": "qt_drop_format",
        "_ZN14QSurfaceFormat17setRenderableTypeENS_14RenderableTypeE": "qt_type",
        "_ZN14QSurfaceFormat10setVersionEii": "qt_version",
        "_ZN14QSurfaceFormat16setDefaultFormatERKS_": "qt_set_format",
    })
    app = objects[0]
    pc = 0xd6428
    require(app.elf.name == "quickshell" and pc not in app.refs and
            app.at("III", pc - 8) == (0x90002f50, 0xf9406e10, 0xd61f0200), "unexpected Quickshell main thunk")
    app.adapt_site(pc, ["stp x0,x1,[sp,#-48]!", "stp x2,x16,[sp,#16]", "str x30,[sp,#32]",
                        app.call("_lx_qt_prepare"), "ldr x30,[sp,#32]", "ldp x2,x16,[sp,#16]",
                        "ldp x0,x1,[sp],#48", "br x16"])
    imports = {name for image in objects for name, section, _ in symbols(image)
               if not section and (name.startswith("egl") or
                                   (name.startswith("gl") and len(name) > 2 and name[2].isupper()))}
    slots = []
    for library in ("libEGL.so.1", "libOpenGL.so.0", "libGLX.so.0"):
        image = images[library]
        for name, section, addr in symbols(image):
            if not section or name not in imports:
                continue
            if image.at("I", addr)[0] == 0xd503245f:
                addr += 4
            require(0 < addr < image.rx[5] and addr not in image.refs and name not in slots and
                    name.isascii() and name.isalnum(), "unexpected GL dispatch entry")
            image.adapt_site(addr, [image.page(16, "_lx_qt_slots"), "add x16,x16," + image.low("_lx_qt_slots"),
                                    f"ldr x16,[x16,#{8 * len(slots)}]", "br x16"])
            slots.append(name)
    require(set(slots) == imports and len(slots) == 50, "unexpected Qt GL imports")
    return slots


def build(linux, offline, source):
    index = json.loads(checked(desktop.INDEX_PATH.read_bytes(), desktop.INDEX, "desktop operand index"))
    for path in ELFS:
        index[path.name] = ([], 0, 0)
    with tempfile.TemporaryDirectory(dir="build") as folder:
        work = Path(folder).resolve()
        files = resources(work, offline, source)
        offsets = {}
        payload = assets.serialize(files, offsets)
        images = desktop.graph("quickshell")
        paths = modules.extend(images, list(ELFS), [(desktop.ROOT, desktop.ELFS), (work, ELFS)])
        require(paths == [""] * 95 + ["/" + str(p) for p in ELFS], "unexpected Qt EGL dependencies")
        qt.emit_assets(work, payload, offsets, linux, ARCHIVE, {PLUGIN: ("egl", len(files[str(PLUGIN)]))})
        with Path("build/root-qt-egl.s").open("w") as out:
            root_ui.manifest(out, linux, images, list(ELFS), {Path(path): data for path, data in files.items()})
    folder = Path("build/objects-qt-egl")
    folder.mkdir(exist_ok=True)
    objects = [desktop.DesktopImage(e, i, linux, index[e.name], folder) for i, e in enumerate(images)]
    slots = prepare(objects)
    with Path("build/qt-egl.s").open("w") as out:
        plan.emit(objects, linux, out, adjacent=True)
        plan.emit_paths(paths, out)
        print(".globl _lx_qt_names\n_lx_qt_names:", file=out)
        for name in slots:
            print(f'.asciz "{name}"', file=out)
        print(".byte 0", file=out)
    if linux:
        print(" ".join(f"-Wl,--defsym,{o.delta}={o.data}-{o.text}" for o in objects))


if __name__ == "__main__":
    args = sys.argv[1:]
    offline = args[:1] == ["--offline"]
    if offline:
        args = args[1:]
    require(len(args) >= 2 and args[0] == "--pond" and args[2:] in ([], ["--linux"]),
            "Use [--offline] --pond DIR [--linux]")
    build(len(args) == 3, offline, args[1])
