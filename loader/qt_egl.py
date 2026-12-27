import json
import sys
import tempfile
from pathlib import Path

import assets
import desktop
import egl_client
import modules
import plan
import qt
import root_ui
import winit_plan as winit
from elf import QT_PLUGINS, require
from fetch import KEYRING, checked, members

NAME = "libqt-plugin-wayland-egl.so"
PLUGIN = QT_PLUGINS[NAME] / NAME
DIGEST = "7faeca5db18977e32d2b68258b6b12b342fdc6470d7c0891df34fcb049152977"
ARCHIVE = Path("build/qt-egl-assets.bin")
ELFS = qt.ELFS | qt.pond.ELFS | {PLUGIN: DIGEST, winit.WINDOW: winit.DIGEST}
CONTROLS_INDEX = "e3bfbc7df10e4e2dd67234e1fe19a6357e424df6a023a9fd77fbad0cb6667b3c"
QML = {
    "libeffectsplugin.so": (
        "71a674ba389065781473093fb68de11fbfdd9b899349a96ad6c78ed5e30c2aef",
        "997ad20e04d0dd0148af424c5d2e665cae25d4bc37169c3d9c10d8dfcefcfa3b"),
    "libqmlshapesplugin.so": (
        "d662ffce62a6bed987dc1707c3f91bc9f6b0821fb06aa8d2157b096565988467",
        "638c728aa6cf637bfb9322bce20fff6d9dd6eb24ea58ff1fe5e9cbef6249ffd5"),
    "libqtquickcontrols2basicstyleplugin.so": (
        "9e0aab0630f2c9cb3dfe7c5e6ea685cc3dfb4e1649b7489aaf45c2ebc9a2d34a",
        "ed515d9af22e189862333cad6653057d0483b1a96a3842a970dfe38cd6a28707"),
    "libqtquickcontrols2fusionstyleimplplugin.so": (
        "e7aec4ab31650832cb5dfff4e7a94960dd019b7b3d346aeb3cd20c64c71287b1",
        "4aaf8e42b9a77c889e0a631f6bd3bd70d16b5464f68050f9f4ea433cb3a1f202"),
    "libqtquickcontrols2fusionstyleplugin.so": (
        "4e0ae9fd02044cb0f711bd1ce646ed2be23486349a913025e28275cfe0ba8316",
        "cda0e01bb6bdb18d5b69fc36ff6b31108af36e2273d973f1a6ee292a966f1be8"),
    "libqtquickcontrols2implplugin.so": (
        "f52314f84bc4e67bca9b20f80bf76a754f4b292e087c82018dce38d36e0deea2",
        "81a62f92112c27172d2e0e04f3b59a37fbe261a10dd063c90299692c1ee745b0"),
    "libqtquickcontrols2plugin.so": (
        "faeec4f00aeb3865f20b508fe2c59f800db223cabb3304714c3d71880d7b949d",
        "f837f93f7b6156990d34e70b40004434c051b897c862351376c4464b7ad06ee2"),
    "libqtquicktemplates2plugin.so": (
        "e57c565bd70160a56303f84b966b63fa0be0a107e4a691b1ef415a84507f790c",
        "715ee13553e4a686630bcfbbb14623973c32f623022da6dc6478612ea139e991"),
    "libquickwindowplugin.so": (
        "51c7133d8be79f4cfdd63f2f9277b83d79f53217ef82aeaa7106a650fc6cff6e",
        "4502712ef69f11b2d948fcf9196048cc09c3069394d8fb10530415f06397652d"),
}
LIBRARIES = {
    Path("usr/lib/libQt6QuickControls2.so.6"): "f329dbc9753a28927027878dd7c377bec52c1aab6c73be6a231b57329f40308b",
    Path("usr/lib/libQt6QuickControls2Basic.so.6"): "bb29b2a87eac2c3fed746721a481a2ac5cd272a365e27ac1ab3b96941070e2c7",
    Path("usr/lib/libQt6QuickControls2Fusion.so.6"): "c601781b5e4bda215d367cfb99542329934c7991f0a3745f5ec6fe0e6738112b",
    Path("usr/lib/libQt6QuickControls2FusionStyleImpl.so.6"): "14d62230cf20b32a38bc5cef3f8c08affd68e858b0fcd8a5381206a5995ade49",
    Path("usr/lib/libQt6QuickControls2Impl.so.6"): "5b6b2c6659c74ab8d0a0e54da995ba27b8b5780277b3baca2765194ab3e50b44",
    Path("usr/lib/libQt6QuickEffects.so.6"): "ab200738f71de81085bbe6e0d3a8217d55d2d032b7a8a6651be24de0ea829ccb",
    Path("usr/lib/libQt6QuickShapes.so.6"): "b4a258d597652237ead311dd6564c743961978b45b8c909cae8a2a028af6011e",
    Path("usr/lib/libQt6QuickTemplates2.so.6"): "186ef1ed28b39f9765aa87be08cd43eb30a019c19c20cb1eb005fdce63928e44",
}
PLUGINS = {QT_PLUGINS[name] / name: pair[0] for name, pair in QML.items()}
QMLDIRS = {QT_PLUGINS[name] / "qmldir": pair[1] for name, pair in QML.items()}
CONTROLS = PLUGINS | LIBRARIES
MODULES = ELFS | CONTROLS


def controls(work, offline):
    expected = CONTROLS | QMLDIRS
    sources = {path: str(qt.pond.library_member(path) if path in LIBRARIES else path) for path in expected}
    package = assets.package(work, qt.pond.PACKAGE, offline)
    data = members(package, list(sources.values()))
    return {path: checked(data[src], expected[path], src) for path, src in sources.items()}


def controls_index(images, work):
    names = {path.name for path in CONTROLS}
    notes = {e.name: plan.annotations(e, work / "control.elf", embedded_data=True)
             for e in images if e.name in names}
    encoded = (json.dumps(notes, sort_keys=True, separators=(",", ":")) + "\n").encode()
    checked(encoded, CONTROLS_INDEX, "Qt Quick Controls operand index")
    return notes


def plugin_offsets(paths, offsets):
    with ARCHIVE.with_suffix(".s").open("a") as out:
        print(".p2align 3\n.globl _lx_qt_offsets\n_lx_qt_offsets:", file=out)
        for name in paths:
            path = name.removeprefix("/")
            print(".quad", offsets[path] if Path(path) in PLUGINS else 0, file=out)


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
    files.update({str(path): data for path, data in controls(work, offline).items()})
    for path in MODULES:
        target = work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as out:
            out.write(files[str(path)])
    return files


def prepare(objects):
    images = {o.elf.name: o for o in objects}
    qt.activate_keyboard(images)
    egl_client.bootstrap(images)
    egl_client.export(images["libQt6Gui.so.6"], {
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
    slots = egl_client.bind(images, objects, ("libEGL.so.1", "libOpenGL.so.0", "libGLX.so.0"))
    require(len(slots) == 50, "unexpected Qt GL imports")
    return slots


def build(linux, offline, source, *, partition=False):
    index = json.loads(checked(desktop.INDEX_PATH.read_bytes(), desktop.INDEX, "desktop operand index"))
    for path in ELFS:
        index[path.name] = ([], 0, 0)
    with tempfile.TemporaryDirectory(dir="build") as folder:
        work = Path(folder).resolve()
        files = resources(work, offline, source)
        offsets = {}
        payload = assets.serialize({name: data for name, data in files.items() if Path(name) not in LIBRARIES},
                                   offsets)
        images = desktop.graph("quickshell")
        count = len(images)
        paths = modules.extend(images, list(MODULES), [(desktop.ROOT, desktop.ELFS), (work, MODULES)])
        require(paths == [""] * count + ["/" + str(p) for p in MODULES], "unexpected Qt EGL dependencies")
        index.update(controls_index(images, work))
        qt.emit_assets(work, payload, offsets, linux, ARCHIVE, {PLUGIN: ("egl", len(files[str(PLUGIN)]))})
        plugin_offsets(paths, offsets)
        resources_by_path = {Path(path): data for path, data in files.items()}
        with Path("build/root-qt-egl.s").open("w") as out:
            root_ui.manifest(out, linux, images, list(MODULES), resources_by_path)
        if partition:
            root_ui.emit_session(work, Path("build"), resources_by_path, linux)
    folder = Path("build/objects-qt-egl")
    folder.mkdir(exist_ok=True)
    objects = [desktop.DesktopImage(e, i, linux, index[e.name], folder) for i, e in enumerate(images)]
    slots = prepare(objects)
    with Path("build/qt-egl.s").open("w") as out:
        plan.emit(objects, linux, out, adjacent=True)
        plan.emit_paths(paths, out)
        egl_client.names(out, slots)
    if linux:
        print(" ".join(f"-Wl,--defsym,{o.delta}={o.data}-{o.text}" for o in objects))


if __name__ == "__main__":
    args = sys.argv[1:]
    offline = args[:1] == ["--offline"]
    if offline:
        args = args[1:]
    partition = args[:1] == ["--partition"]
    if partition:
        args = args[1:]
    require(len(args) >= 2 and args[0] == "--pond" and args[2:] in ([], ["--linux"]),
            "Use [--offline] [--partition] --pond DIR [--linux]")
    build(len(args) == 3, offline, args[1], partition=partition)
