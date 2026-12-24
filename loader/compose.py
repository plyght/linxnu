import io
import json
import sys
import tarfile
from pathlib import Path

from catalog import ROOT, ELFS, PROGRAMS, FILESYSTEM, PACKAGES, SHELL
from elf import MAX_IMAGES, closure, load, require
from fetch import CACHE, checked
from plan import INDEX_PATH, INDEX, LinkedImage, distro, emit
from roots import BASE, describe, make_image, materialize

PROGRAM_ORDER = ("bash",) + tuple(name for name in PROGRAMS if name != "bash")
NAMES = {path.name: path for path in ELFS}
FOLDER = Path("build/arch-roots")


def arch_files():
    files = {}
    raw = (CACHE / Path(FILESYSTEM).name).read_bytes()
    checked(raw, PACKAGES[FILESYSTEM][0], FILESYSTEM)
    names = {"bin", "lib", "sbin", "usr/sbin", "etc/passwd", "etc/group", "etc/arch-release",
             "usr/lib/os-release", "etc", "root", "tmp", "run", "dev", "proc",
             "usr", "usr/bin", "usr/lib", "var"}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:xz") as archive:
        for member in archive:
            if member.name not in names:
                continue
            path = Path(member.name)
            require(path not in files, "duplicate member")
            require(member.isdir() or member.isfile() or member.issym(), "bad type")
            require(not member.issym() or member.linkname in ("usr/bin", "bin", "usr/lib"), "bad link")
            files[path] = member, archive.extractfile(member).read() if member.isfile() else None
    require({p.as_posix() for p in files} == names, "missing Arch base file")
    for path, digest in ELFS.items():
        data = load(ROOT / path, digest).data
        member = tarfile.TarInfo(path.as_posix())
        member.mode = 0o755
        files[path] = member, data
    raw = (CACHE / Path(SHELL).name).read_bytes()
    checked(raw, PACKAGES[SHELL][0], SHELL)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:xz") as archive:
        link = archive.getmember("usr/bin/sh")
        require(link.issym() and link.linkname == "bash", "invalid Arch shell link")
        files[Path(link.name)] = link, None
    return files


def roots(create):
    BASE.mkdir(parents=True, exist_ok=True)
    FOLDER.mkdir(parents=True, exist_ok=True)
    files = arch_files()
    for kind in ("ext4", "btrfs-16"):
        image = FOLDER / (kind + ".img")
        if create:
            make_image(kind, files, image, "@")
            describe(image, files)
        materialize(image, files)
        print("Verified signed Arch files for", kind)


def generate(path, linux):
    require(len(NAMES) == len(ELFS), "duplicate catalog name")
    index = INDEX_PATH.read_bytes()
    distro.digest(index, INDEX, "Arch operand index")
    annotations = json.loads(index)
    objects = []
    ids = {}
    programs = []
    for program in PROGRAM_ORDER:
        graph = closure(program)
        for elf in graph:
            if elf.name not in ids:
                ids[elf.name] = len(objects)
                objects.append(LinkedImage(elf, len(objects), linux, annotations[elf.name]))
        layout = [ids[elf.name] for elf in graph]
        require(layout[1] == 1 and len(objects) <= MAX_IMAGES, "unexpected interpreter or image count")
        app = graph[0]
        code = app.sections[".text"]
        require(code[3] <= app.entry < code[3] + code[5], "entry outside .text")
        programs.append([len(layout), app.entry, code[3], code[3] + code[5], *layout,
                         *([0] * (MAX_IMAGES - len(layout)))])
    with path.open("w") as target:
        emit(objects, linux, target)
        print(".p2align 3\n.globl _bundle_count\n_bundle_count:\n.quad", len(programs), file=target)
        print(".globl _bundle_programs\n_bundle_programs:", file=target)
        for record in programs:
            print(".quad " + ",".join(map(str, record)), file=target)
        print(".globl _bundle_files\n_bundle_files:", file=target)
        offset = 0
        for obj in objects:
            name = "/" + NAMES[obj.elf.name].as_posix()
            require(len(name) < 80, "path too long")
            print(f'.quad {offset},{len(obj.elf.data)}\n.asciz "{name}"\n.space {79 - len(name)}', file=target)
            offset += len(obj.elf.data)
        print(".globl _bundle_blob\n_bundle_blob:", file=target)
        for obj in objects:
            print(f'.incbin "{ROOT / NAMES[obj.elf.name]}"', file=target)
    print(f"{len(programs)} executables, {len(objects)} distinct objects, {offset} bytes verified")
    if linux:
        print(" ".join(f"-Wl,--defsym,{o.delta}={o.data}-{o.text}" for o in objects))


if __name__ == "__main__":
    if sys.argv[1:] in (["--images"], ["--materialize"]):
        roots(sys.argv[1] == "--images")
    elif len(sys.argv) in (2, 3) and sys.argv[2:] in ([], ["--linux"]):
        generate(Path(sys.argv[1]), "--linux" in sys.argv[2:])
    else:
        raise SystemExit("Use --images, --materialize or output.s [--linux]")
