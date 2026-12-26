import hashlib
import sys
import tarfile
import tempfile
from pathlib import Path

import assets
import winit
from desktop_packages import ELFS, regular, require
from fetch import checked, members

CONFIG = Path("etc/xdg/niri/config.kdl")
CHUNK = 65536


def contents(work, offline=False):
    with tempfile.TemporaryDirectory(dir=work) as folder:
        scratch = Path(folder).resolve()
        files = assets.resources(scratch, offline)
        assets.archive(files)
        data = assets.package(scratch, winit.PACKAGE, offline)
        library = checked(members(data, [winit.MEMBER])[winit.MEMBER], winit.DIGEST, winit.MEMBER)
    files = {Path(name): data for name, data in files.items()}
    files[CONFIG] = Path(__file__).with_name("niri.kdl").read_bytes()
    files[winit.WINDOW] = library
    return files


def include(files, work, offline=False):
    for path, data in contents(work, offline).items():
        require(path not in files and data, "conflicting graphical resource")
        member = tarfile.TarInfo(path.as_posix())
        member.mode = 0o444
        files[path] = member, data


def emit(out, linux, files):
    images, _ = winit.graph()
    paths = {p.name: p for p in [*ELFS, winit.WINDOW]}
    require(len(paths) == len(ELFS) + 1 and len(images) == 59, "unexpected Niri file set")
    sources = {paths[e.name]: e.data for e in images}
    require(sources[winit.WINDOW] == files[winit.WINDOW], "wrong window library")
    sources.update(files)
    require(len(sources) == 97, "unexpected graphical root entries")
    regular(assets.KEYMAP, 71416, assets.MAP_DIGEST)
    section = ".section .rodata" if linux else ".section __TEXT,__const"
    print(section, file=out)
    print(".p2align 3\n.globl _lx_root_entries\n_lx_root_entries:", file=out)
    for path, data in sources.items():
        name = "/" + path.as_posix()
        require(name.isascii() and len(name) < 96 and 0 < len(data) <= 32 << 20, "invalid root entry")
        print(f'.quad {len(data)}\n.asciz "{name}"\n.space {95 - len(name)}', file=out)
    print(".globl _lx_root_hashes\n_lx_root_hashes:", file=out)
    for data in sources.values():
        for start in range(0, len(data), CHUNK):
            digest = hashlib.sha256(data[start:start + CHUNK]).digest()
            print(".byte " + ",".join(map(str, digest)), file=out)
    print(".globl _lx_root_end\n_lx_root_end:", file=out)
    print(".p2align 3\n.globl _lx_keymap\n_lx_keymap:", file=out)
    print(f'.incbin "{assets.KEYMAP}"', file=out)
    print(".byte 0\n.globl _lx_keymap_end\n_lx_keymap_end:", file=out)


if __name__ == "__main__":
    require(sys.argv[1:] in ([], ["--linux"]), "Use [--linux]")
    with Path("build/root-ui.s").open("w") as target:
        emit(target, "--linux" in sys.argv, contents(Path("build")))
