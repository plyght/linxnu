import json
import sys
import tempfile
from pathlib import Path

import assets
import desktop
import egl_client
import modules
import plan
import pond
from desktop_packages import regular, require
from elf import QT_PLUGINS
from fetch import CACHE, checked, members

PACKAGE = "extra/qt6-base-6.12.1-2-aarch64.pkg.tar.xz"
GLIBC = "core/glibc-2.43+r22+g8362e8ce10b2-2-aarch64.pkg.tar.xz"
CTYPE = "usr/lib/locale/C.utf8/LC_CTYPE"
CTYPE_DIGEST = "40680545df4f92443c15e7c6f51a7fdc9154ebedd9eff1ed5c48437039add365"
CONFIG = "etc/xdg/quickshell/shell.qml"
ARCHIVE = Path("build/qt-assets.bin")
DIGEST = "6330f9595f5e7411eea953b5158452712a7aaa3f363fcd28f46c507f7de46ecc"
POND_DIGEST = "864966149f567f2ed5a888f7942b1f47a5a6084e6c68e2a0aefc0293a0538e26"
PLUGINS = {
    "libqwayland.so": ("platform", 67936, "517b0c096209b17b0b8bb94562954e774c9bad77c130629087a767c156c8cab1"),
    "libxdg-shell.so": ("shell", 199768, "1e28c7339d85c420cdbc98b775c0c6fd0e4076679a1b3e0aa1a32764e5c9afa2"),
}
ELFS = {QT_PLUGINS[name] / name: digest for name, (_, _, digest) in PLUGINS.items()}


def resources(work, offline, source=None):
    require(not any(p.is_symlink() for p in (CACHE, *CACHE.parents)), "redirected package cache")
    with tempfile.TemporaryDirectory(dir=work) as folder:
        scratch = Path(folder).resolve()
        files = assets.resources(scratch, offline)
        assets.archive(files)
        locale = members(assets.package(scratch, GLIBC, offline), [CTYPE])[CTYPE]
        files[CTYPE] = checked(locale, CTYPE_DIGEST, CTYPE)
        if source is not None:
            files.update(pond.resources(scratch, source, offline))
        data = assets.package(scratch, PACKAGE, offline)
    plugins = members(data, [str(path) for path in ELFS])
    for path, digest in ELFS.items():
        name = str(path)
        require(len(plugins[name]) == PLUGINS[path.name][1], "invalid Qt plugin size")
        files[name] = checked(plugins[name], digest, name)
    for name, size, digest in (
        ("shell.qml", 5452, "df240404a6a93dc794e7c4defaf3a67b73819ffdc348325166d6574f661b2a07"),
        ("CommandWindow.qml", 12771, "0846f6d69ec2b158e0f266a91c235aed64ab9677747e7c1ca84273163f2311ee"),
    ):
        files["etc/xdg/quickshell/" + name] = regular(Path(__file__).with_name(name), size, digest)
    return files


def stage(work, offline, source=None):
    files = resources(work, offline, source)
    offsets = {}
    digest = POND_DIGEST if source is not None else DIGEST
    payload = checked(assets.serialize(files, offsets), digest, "Quickshell assets")
    for name, content in files.items():
        target = work / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as out:
            out.write(content)
    return payload, offsets


def graph(work, with_pond=False):
    images = desktop.graph("quickshell")
    count = len(images)
    images_on_disk = ELFS | pond.ELFS if with_pond else ELFS
    paths = modules.extend(images, list(images_on_disk), [(desktop.ROOT, desktop.ELFS), (work, images_on_disk)])
    require(paths == [""] * count + ["/" + str(p) for p in images_on_disk], "unexpected Qt plugin dependencies")
    return images, paths


def emit_assets(work, payload, offsets, linux, archive=ARCHIVE, extra=None):
    source = work / archive.with_suffix(".s").name
    assets.assemble(work, payload, source, linux, archive)
    with source.open("a") as out:
        exports = {path: PLUGINS[path.name][:2] for path in ELFS}
        if str(pond.PLUGIN) in offsets:
            exports[pond.PLUGIN] = ("core", 67936)
        if extra:
            exports.update(extra)
        for path, (name, length) in exports.items():
            start = offsets[str(path)]
            for suffix, offset in (("", start), ("_end", start + length)):
                symbol = "_lx_qt_" + name + suffix
                print(f".globl {symbol}\n.set {symbol}, _lx_assets + {offset}", file=out)
    source.replace(archive.with_suffix(".s"))


def activate_keyboard(images):
    image = images["libQt6WaylandClient.so.6"]
    prefix = "_ZN15QtWaylandClient15QWaylandDisplay"
    functions = {name[len(prefix):]: address for name, section, address in egl_client.symbols(image)
                 if section and name.startswith(prefix)}
    activate = functions.get("21handleWindowActivatedEPNS_14QWaylandWindowE")
    update = functions.get("17handleWaylandSyncEv")
    require(activate and update and activate + 0xe8 <= image.rx[5] and update + 0x48 <= image.rx[5],
            "missing Qt Wayland activation handlers")
    pc = activate + 0xe4
    require(pc not in image.refs and image.at("4I", pc - 12) == (0xb00005a1, 0xf943bc21, 0xaa1403e0, 0xd63f0020)
            and image.at("2I", update) == (0xa9bd7bfd, 0x910003fd), "unexpected Qt Wayland activation sequence")
    image.adapt_site(pc, ["blr x1", "mov x0,x20", f"bl {image.text}+{update}"])
    skip_queued_focus = update + 0x44
    require(skip_queued_focus not in image.refs and image.at("2I", skip_queued_focus - 4) == (0xeb13001f, 0x54000300),
            "unexpected Qt Wayland focus comparison")
    image.refs[skip_queued_focus] = (4, "nop")


def build(linux, offline, source=None):
    encoded = desktop.INDEX_PATH.read_bytes()
    checked(encoded, desktop.INDEX, "desktop operand index")
    index = json.loads(encoded)
    for path in ELFS | pond.ELFS:
        index[path.name] = ([], 0, 0)
    with tempfile.TemporaryDirectory(dir="build") as folder:
        work = Path(folder).resolve()
        payload, offsets = stage(work, offline, source)
        images, paths = graph(work, source is not None)
        emit_assets(work, payload, offsets, linux)
    folder = Path("build/objects-qt")
    folder.mkdir(exist_ok=True)
    objects = [desktop.DesktopImage(e, i, linux, index[e.name], folder) for i, e in enumerate(images)]
    activate_keyboard({obj.elf.name: obj for obj in objects})
    with Path("build/qt.s").open("w") as out:
        plan.emit(objects, linux, out, adjacent=True)
        plan.emit_paths(paths, out)
    if linux:
        print(" ".join(f"-Wl,--defsym,{o.delta}={o.data}-{o.text}" for o in objects))


if __name__ == "__main__":
    args = sys.argv[1:]
    offline = args[:1] == ["--offline"]
    if offline:
        args = args[1:]
    source = None
    if len(args) >= 2 and args[0] == "--pond":
        source, args = args[1], args[2:]
    require(args in ([], ["--linux"]), "Use [--offline] [--pond DIR] [--linux]")
    build(bool(args), offline, source)
