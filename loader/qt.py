import json
import sys
import tempfile
from pathlib import Path

import assets
import desktop
import modules
import plan
from desktop_packages import regular, require
from elf import QT_PLUGINS
from fetch import CACHE, checked, members

PACKAGE = "extra/qt6-base-6.12.1-2-aarch64.pkg.tar.xz"
GLIBC = "core/glibc-2.43+r22+g8362e8ce10b2-2-aarch64.pkg.tar.xz"
CTYPE = "usr/lib/locale/C.utf8/LC_CTYPE"
CONFIG = "etc/xdg/quickshell/shell.qml"
ARCHIVE = Path("build/qt-assets.bin")
DIGEST = "bb4c074a5c060956ec57e7566127b40299b8139237f0a919b783aac84b4134d5"
PLUGINS = {
    "libqwayland.so": ("platform", 67936, "517b0c096209b17b0b8bb94562954e774c9bad77c130629087a767c156c8cab1"),
    "libxdg-shell.so": ("shell", 199768, "1e28c7339d85c420cdbc98b775c0c6fd0e4076679a1b3e0aa1a32764e5c9afa2"),
}
ELFS = {QT_PLUGINS[name] / name: digest for name, (_, _, digest) in PLUGINS.items()}


def stage(work, offline):
    require(not any(p.is_symlink() for p in (CACHE, *CACHE.parents)), "redirected package cache")
    with tempfile.TemporaryDirectory(dir=work) as folder:
        scratch = Path(folder).resolve()
        files = assets.resources(scratch, offline)
        assets.archive(files)
        locale = members(assets.package(scratch, GLIBC, offline), [CTYPE])[CTYPE]
        files[CTYPE] = checked(locale, "40680545df4f92443c15e7c6f51a7fdc9154ebedd9eff1ed5c48437039add365", CTYPE)
        data = assets.package(scratch, PACKAGE, offline)
    plugins = members(data, [str(path) for path in ELFS])
    for path, digest in ELFS.items():
        name = str(path)
        require(len(plugins[name]) == PLUGINS[path.name][1], "invalid Qt plugin size")
        files[name] = checked(plugins[name], digest, name)
    files[CONFIG] = regular(Path(__file__).with_name("shell.qml"), 1539,
                            "f2c92fc6514c560ea59d9474a680da93c51956fcbcef74bfadfff4ff6aa01d57")
    offsets = {}
    payload = checked(assets.serialize(files, offsets), DIGEST, "Quickshell assets")
    for name, content in files.items():
        target = work / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as out:
            out.write(content)
    return payload, offsets


def graph(work):
    images = desktop.graph("quickshell")
    require(len(images) == 95, "unexpected Quickshell image count")
    paths = modules.extend(images, list(ELFS), [(desktop.ROOT, desktop.ELFS), (work, ELFS)])
    require(paths == [""] * 95 + ["/" + str(p) for p in ELFS], "unexpected Qt plugin dependencies")
    return images, paths


def emit_assets(work, payload, offsets, linux):
    source = work / "qt-assets.s"
    assets.assemble(work, payload, source, linux, ARCHIVE)
    with source.open("a") as out:
        for path in ELFS:
            name, length, _ = PLUGINS[path.name]
            start = offsets[str(path)]
            for suffix, offset in (("", start), ("_end", start + length)):
                symbol = "_lx_qt_" + name + suffix
                print(f".globl {symbol}\n.set {symbol}, _lx_assets + {offset}", file=out)
    source.replace("build/qt-assets.s")


def build(linux, offline):
    encoded = desktop.INDEX_PATH.read_bytes()
    checked(encoded, desktop.INDEX, "desktop operand index")
    index = json.loads(encoded)
    for name in PLUGINS:
        index[name] = ([], 0, 0)
    with tempfile.TemporaryDirectory(dir="build") as folder:
        work = Path(folder).resolve()
        payload, offsets = stage(work, offline)
        images, paths = graph(work)
        emit_assets(work, payload, offsets, linux)
    folder = Path("build/objects-qt")
    folder.mkdir(exist_ok=True)
    objects = [desktop.DesktopImage(e, i, linux, index[e.name], folder) for i, e in enumerate(images)]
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
    require(args in ([], ["--linux"]), "Use [--offline] [--linux]")
    build(bool(args), offline)
