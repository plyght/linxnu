import sys
import tarfile
import tempfile
from pathlib import Path

import assets
import qt
import winit_plan as winit
from desktop_packages import ALIASES, ELFS, regular, require
from elf import file_digests
from fetch import checked, members

CONFIG = Path("etc/xdg/niri/config.kdl")


def niri_files(scratch, offline):
    data = assets.package(scratch, winit.PACKAGE, offline)
    library = checked(members(data, [winit.MEMBER])[winit.MEMBER], winit.DIGEST, winit.MEMBER)
    return {CONFIG: Path(__file__).with_name("niri.kdl").read_bytes(), winit.WINDOW: library}


def contents(work, offline=False):
    with tempfile.TemporaryDirectory(dir=work) as folder:
        scratch = Path(folder).resolve()
        files = assets.resources(scratch, offline)
        assets.archive(files)
        return {Path(name): data for name, data in files.items()} | niri_files(scratch, offline)


def qt_files(scratch, source, offline):
    payload, offsets = qt.stage(scratch, offline, source)
    files = {name: (scratch / name).read_bytes() for name in offsets}
    require(assets.serialize(files) == payload, "changed Quickshell resource")
    return {Path(name): data for name, data in files.items()}


def include(files, work, offline=False, source=None):
    with tempfile.TemporaryDirectory(dir=work) as folder:
        scratch = Path(folder).resolve()
        resources = qt_files(scratch, source, offline)
        assets.package(scratch, assets.KEYRING, offline)
        niri = niri_files(scratch, offline)
        if source is not None:
            import qt_egl
            niri[qt_egl.PLUGIN] = qt_egl.plugin(scratch, offline)
            niri.update(qt_egl.controls(scratch, offline))
        require(resources.keys().isdisjoint(niri), "duplicate desktop path")
        resources.update(niri)
    for path, data in resources.items():
        require(path not in files and data, "conflicting graphical resource")
        member = tarfile.TarInfo(path.as_posix())
        member.mode = 0o644 if path.is_relative_to("usr/share") else 0o444
        files[path] = member, data


def library_links():
    from qt_egl import LIBRARIES
    return {winit.WINDOW: Path(winit.MEMBER),
            **{path: qt.pond.library_member(path) for path in (qt.pond.CORE, *LIBRARIES)}}


def manifest(out, linux, images, plugins, files):
    aliases = ALIASES | library_links()
    paths = {p.name: p for p in [*ELFS, *plugins]}
    require(len(paths) == len(ELFS) + len(plugins), "ambiguous desktop object")
    sources = {paths[e.name]: e.data for e in images}
    mapped = {paths[e.name]: len(e.prepared()[0]) for e in images}
    require(len(sources) == len(images) and sources.keys() & files.keys() == set(plugins),
            "unexpected desktop object set")
    for path in plugins:
        require(sources[path] == files[path], "wrong desktop plugin")
    sources.update(files)
    section = ".section .rodata" if linux else ".section __TEXT,__const"
    print(section, file=out)
    print(".p2align 3\n.globl _lx_root_info\n_lx_root_info:", file=out)
    print(f".quad {len(images)},{len(sources)}", file=out)
    print(".globl _lx_root_entries\n_lx_root_entries:", file=out)
    for path, data in sources.items():
        name = "/" + path.as_posix()
        require(name.isascii() and len(name) < 96 and 0 < len(data) <= 32 << 20, "invalid root entry")
        print(f'.quad {len(data)},{mapped.get(path, 0)}\n.asciz "{name}"\n.space {95 - len(name)}', file=out)
        member = ""
        if path in aliases:
            target = aliases[path]
            require(path.parent == target.parent and path.is_relative_to("usr/lib") and path in mapped,
                    "invalid library alias")
            member = "/" + target.as_posix()
        elif path.is_relative_to(assets.XKB_LINK):
            member = "/" + (assets.XKB_TARGET / path.relative_to(assets.XKB_LINK)).as_posix()
        require(member.isascii() and len(member) < 96, "invalid package member")
        print(f'.asciz "{member}"\n.space {95 - len(member)}', file=out)
    print(".globl _lx_root_hashes\n_lx_root_hashes:", file=out)
    for data in sources.values():
        hashes = file_digests(data)
        for offset in range(0, len(hashes), 32):
            print(".byte " + ",".join(map(str, hashes[offset:offset + 32])), file=out)
    print(".globl _lx_root_end\n_lx_root_end:", file=out)


def emit(out, linux, files):
    images, _ = winit.graph()
    require(len(images) == 59 and len(files) == 39, "unexpected Niri file set")
    manifest(out, linux, images, [winit.WINDOW], files)
    regular(assets.KEYMAP, 71416, assets.MAP_DIGEST)
    print(".p2align 3\n.globl _lx_keymap\n_lx_keymap:", file=out)
    print(f'.incbin "{assets.KEYMAP}"', file=out)
    print(".byte 0\n.globl _lx_keymap_end\n_lx_keymap_end:", file=out)


def session_files(files):
    resources = {"run/xdg/niri/config.kdl": Path(__file__).with_name("niri.kdl").read_bytes(),
                 "run/fonts/fonts.conf": files[Path("etc/fonts/fonts.conf")]}
    for name in assets.RESOURCES[assets.FONTS]:
        path = Path(name)
        resources["run/fonts/" + str(path.relative_to("usr/share"))] = files[path]
    for name, data in files.items():
        if name.is_relative_to("etc/xdg/quickshell"):
            require(name.suffix in (".qml", ".js") or name in (Path("etc/xdg/quickshell/LICENSE"),
                Path("etc/xdg/quickshell/wallpaper/daylight/sky.frag.qsb"),
                Path("etc/xdg/quickshell/wallpaper/desktop/dither.frag.qsb")), "unexpected session configuration file")
            resources["run/" + str(name.relative_to("etc"))] = data
    require("run/xdg/quickshell/shell.qml" in resources, "missing Quickshell session configuration")
    return assets.serialize(resources)


def emit_session(scratch, work, files, linux):
    assets.assemble(scratch, session_files(files), work / "session-config.s", linux, work / "session-config.bin")


def emit_qt(out, linux, work, source=None, offline=False):
    with tempfile.TemporaryDirectory(dir=work) as folder:
        scratch = Path(folder).resolve()
        files = qt_files(scratch, source, offline)
        images, paths = qt.graph(scratch, source is not None)
        plugins = [Path(path[1:]) for path in paths if path]
        manifest(out, linux, images, plugins, files)
        emit_session(scratch, work, files, linux)


if __name__ == "__main__":
    args = sys.argv[1:]
    panel = args[:1] == ["--qt"]
    if panel:
        args = args[1:]
    source = None
    if panel and len(args) >= 2 and args[0] == "--pond":
        source, args = args[1], args[2:]
    require(args in ([], ["--linux"]), "Use [--qt [--pond DIR]] [--linux]")
    work = Path("build")
    with (work / ("root-qt.s" if panel else "root-ui.s")).open("w") as target:
        if panel:
            emit_qt(target, bool(args), work, source)
        else:
            emit(target, bool(args), contents(work))
