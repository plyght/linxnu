import io
import json
import sys
import tarfile
from pathlib import Path

import egl_client
from catalog import ROOT, ELFS, PROGRAMS, FILESYSTEM, PACKAGES, SHELL, PYTHON
from clients import DECORATIONS
from elf import MAX_IMAGES, NAME, PYTHON_EXTENSIONS, closure, file_digests, load, require
from fetch import CACHE, checked, members
from plan import INDEX_PATH, INDEX, distro, emit
from roots import BASE, BYTES, describe, make_image, materialize

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "threads"))
from emit import ThreadImage

PROGRAM_ORDER = ("bash",) + tuple(name for name in PROGRAMS if name != "bash")
NAMES = {path.name: path for path in ELFS}
FOLDER = Path("build/arch-roots")
PROFILES = {"": (), "niri": ("niri",), "desktop": ("niri", "quickshell")}
BUS_CLIENTS = ("dbus-send", "gdbus")
UTILITIES = ("base32", "base64", "basename", "chgrp", "chmod", "chown", "comm", "cut", "date", "dd", "df",
             "dirname", "du", "env", "expand", "false", "fold", "groups", "head", "id", "join", "link",
             "ln", "ls", "mkdir", "mktemp", "nl", "nproc", "numfmt", "od", "paste", "pathchk", "printenv",
             "printf", "pwd", "readlink", "realpath", "rm", "rmdir", "seq", "sleep", "sort", "split",
             "stat", "tac", "tail", "tee", "touch", "tr", "true", "truncate", "uname", "unexpand", "uniq",
             "unlink", "wc", "whoami")
PYDOC = Path("usr/bin/pydoc3.14")
PYCONFIG = Path("usr/bin/python3.14-config")
TRACKER_PARSER = Path("usr/lib/tinysparql-3.0/libtracker-parser-libicu.so")
ZSH_MODULES = ("zle.so", "complete.so", "compctl.so", "complist.so", "computil.so",
               "zutil.so", "parameter.so", "terminfo.so", "termcap.so", "zleparameter.so")
PYDOC_MODULES = (
    "__future__.py", "_colorize.py", "_opcode_metadata.py", "_py_warnings.py", "_pyrepl/__init__.py",
    "_pyrepl/pager.py", "_sysconfigdata__linux_aarch64-linux-gnu.py", "_weakrefset.py",
    "annotationlib.py", "ast.py", "codeop.py", "collections/__init__.py", "contextlib.py", "copy.py",
    "copyreg.py", "dataclasses.py", "dis.py", "enum.py", "functools.py", "getopt.py", "gettext.py",
    "importlib/__init__.py", "importlib/_abc.py", "inspect.py", "keyword.py", "opcode.py", "operator.py",
    "pkgutil.py", "platform.py", "pydoc.py", "re/__init__.py", "re/_casefix.py", "re/_compiler.py",
    "re/_constants.py", "re/_parser.py", "reprlib.py", "sysconfig/__init__.py", "textwrap.py",
    "threading.py", "token.py", "tokenize.py", "traceback.py", "types.py", "warnings.py", "weakref.py")
JSON_MODULES = (
    "collections/__init__.py", "copyreg.py", "enum.py", "functools.py", "json/__init__.py",
    "json/decoder.py", "json/encoder.py", "json/scanner.py", "keyword.py", "operator.py",
    "re/__init__.py", "re/_casefix.py", "re/_compiler.py", "re/_constants.py", "re/_parser.py",
    "reprlib.py", "struct.py", "types.py")


def python_files(scripts=False, *, extensions=False):
    files = {}
    data = (CACHE / Path(PYTHON).name).read_bytes()
    checked(data, PACKAGES[PYTHON][0], PYTHON)
    names = {f"usr/lib/python3.14/{part}" for part in (
        "os.py", "linecache.py", "lib-dynload", "encodings/__init__.py", "encodings/aliases.py",
        "encodings/utf_8.py", "encodings/ascii.py", "encodings/latin_1.py")}
    docs = {f"usr/lib/python3.14/{part}" for part in PYDOC_MODULES}
    if scripts:
        names.update((str(PYDOC), str(PYCONFIG)))
        names.update(docs)
    if extensions:
        names.update(map(str, PYTHON_EXTENSIONS))
        names.update(f"usr/lib/python3.14/{part}" for part in JSON_MODULES)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as archive:
        for member in archive:
            if member.name not in names:
                continue
            path = Path(member.name)
            require(path not in files, "duplicate Python module")
            if path.name == "lib-dynload":
                require(member.isdir(), "unexpected Python module directory")
                files[path] = member, None
            else:
                if path in (PYDOC, PYCONFIG):
                    require(member.mode == 0o755 and member.size <= 4096, "bad Python command")
                limit = 262144 if path in PYTHON_EXTENSIONS else 131072 if member.name in docs else 65536
                require(member.isfile() and 0 < member.size <= limit, "bad Python module")
                files[path] = member, archive.extractfile(member).read()
    require({p.as_posix() for p in files} == names, "missing signed Python files")
    return files


def python_sources(ordinal, graph, release):
    names = {elf.name.partition(".")[0] for elf in graph}
    extras = set(JSON_MODULES) if "_json" in names else set()
    if "array" in names:
        extras.update(("collections/__init__.py", "keyword.py", "operator.py", "reprlib.py"))
    if "_struct" in names:
        extras.add("struct.py")
    skip = {Path("usr/lib/python3.14", part) for part in set(JSON_MODULES) - extras}
    return [(ordinal, path, data) for path, (_, data) in (release or python_files()).items()
            if data and path not in PYTHON_EXTENSIONS and path not in skip]


def include_elf(files, path, data):
    if path in files:
        require(files[path][1] == data, "conflicting release file " + str(path))
        return
    member = tarfile.TarInfo(path.as_posix())
    member.mode = 0o755
    files[path] = member, data


def utilities():
    package, = (name for name in PACKAGES if name.startswith("core/coreutils-"))
    raw = checked((CACHE / Path(package).name).read_bytes(), PACKAGES[package][0], package)
    return members(raw, ["usr/bin/" + name for name in UTILITIES])


def terminal_files():
    package, = (name for name in PACKAGES if name.startswith("core/ncurses-"))
    raw = checked((CACHE / Path(package).name).read_bytes(), PACKAGES[package][0], package)
    path = Path("usr/share/terminfo/x/xterm-256color")
    data = members(raw, [path.as_posix()])[path.as_posix()]
    member = tarfile.TarInfo(path.as_posix())
    member.mode = 0o644
    return {path: (member, data)}


def desktop_objects(profile):
    if not profile:
        return {}, {}
    import desktop
    names = {p.name: p for p in desktop.ELFS}
    require(len(names) == len(desktop.ELFS), "ambiguous desktop object")
    graphs = {name: desktop.graph(name) for name in PROFILES[profile]}
    objects = {names[elf.name]: elf for graph in graphs.values() for elf in graph}
    if profile == "desktop":
        from desktop_packages import WAYLAND_SERVER
        if WAYLAND_SERVER not in objects:
            objects[WAYLAND_SERVER] = load(desktop.ROOT / WAYLAND_SERVER, desktop.ELFS[WAYLAND_SERVER],
                                           desktop.ROOT, desktop.ELFS)
        require(objects.keys() == desktop.ELFS.keys(), "incomplete desktop closure")
    return graphs, objects


def shell_files(scripts):
    files = {}
    raw = (CACHE / Path(SHELL).name).read_bytes()
    checked(raw, PACKAGES[SHELL][0], SHELL)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:xz") as archive:
        link = archive.getmember("usr/bin/sh")
        require(link.issym() and link.linkname == "bash", "invalid Arch shell link")
        files[Path(link.name)] = link, None
        if scripts:
            script = archive.getmember("usr/bin/bashbug")
            require(script.isfile() and script.mode == 0o555 and 0 < script.size <= 65536, "invalid Arch Bash script")
            files[Path(script.name)] = script, archive.extractfile(script).read()
    return files


def arch_files(scripts=False):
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
        include_elf(files, path, load(ROOT / path, digest).data)
    files.update(shell_files(scripts))
    files.update(python_files(scripts, extensions=scripts))
    return files


def desktop_user(files):
    for name, record in (("passwd", b"linxnu:!:1100:1101::/home/linxnu:/usr/bin/bash\n"),
                         ("group", b"linxnu:x:1101:\n")):
        path = Path("etc", name)
        member, data = files[path]
        require(data.endswith(b"\n") and all(row.split(b":")[0] != b"linxnu" and
                row.split(b":")[2] != record.split(b":")[2] for row in data.splitlines()),
                "conflicting desktop test account")
        member.size = len(data) + len(record)
        files[path] = member, data + record
    host = tarfile.TarInfo("etc/hostname")
    hostname = b"demo-42.lab\n"
    host.size = len(hostname)
    require(Path(host.name) not in files, "conflicting desktop hostname")
    files[Path(host.name)] = host, hostname
    for path in (Path("home"), Path("home/linxnu")):
        require(path not in files, "conflicting desktop home")
        member = tarfile.TarInfo(path.as_posix())
        member.type = tarfile.DIRTYPE
        member.mode = 0o755
        files[path] = member, None


def root_files(profile, source, offline=False):
    BASE.mkdir(parents=True, exist_ok=True)
    files = arch_files(scripts=profile == "desktop")
    _, extra = desktop_objects(profile)
    for path, elf in extra.items():
        include_elf(files, path, elf.data)
    if profile == "desktop":
        from bus import executable
        from clients import applications
        from root_ui import include
        include(files, BASE, offline=offline, source=source)
        desktop_user(files)
        files.update(terminal_files())
        for name, data in utilities().items():
            include_elf(files, Path(name), data)
        for name in BUS_CLIENTS:
            include_elf(files, Path("usr/bin", name), executable(name).data)
        for path, data in applications(offline=offline).items():
            if path in DECORATIONS:
                require(path not in files, "duplicate window decoration")
                member = tarfile.TarInfo(path.as_posix())
                member.mode = 0o644
                member.size = len(data)
                files[path] = member, data
            else:
                include_elf(files, path, data)
    return files


def link_library(files, path, target):
    require(target not in files and path.parent == target.parent, "conflicting desktop library")
    original, data = files[path]
    require(original.isfile() and data, "missing desktop library")
    link = tarfile.TarInfo(path.as_posix())
    link.type = tarfile.SYMTYPE
    link.linkname = target.name
    member = tarfile.TarInfo(target.as_posix())
    member.mode = original.mode
    member.size = len(data)
    files[path] = link, None
    files[target] = member, data


def split_libraries(files):
    import assets
    from desktop_packages import ALIASES
    from root_ui import library_links
    result = files.copy()
    plugins = {path: member for path, member in library_links().items() if path in files}
    for path, target in (ALIASES | plugins).items():
        link_library(result, path, target)
    for path in files:
        if path.is_relative_to(assets.XKB_LINK):
            target = assets.XKB_TARGET / path.relative_to(assets.XKB_LINK)
            require(target not in result, "conflicting keyboard configuration")
            result[target] = result.pop(path)
    link = tarfile.TarInfo(assets.XKB_LINK.as_posix())
    link.type = tarfile.SYMTYPE
    link.linkname = "/" + assets.XKB_TARGET.as_posix()
    result[assets.XKB_LINK] = link, None
    return result


def roots(create, profile="", source=None):
    folder = Path("build", profile + "-roots") if profile else FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    files = root_files(profile, source)
    variants = ("ext4", "btrfs-16", "btrfs-split", "btrfs-at") if profile == "desktop" else ("ext4", "btrfs-16")
    for kind in variants:
        size = BYTES
        if profile == "desktop":
            size *= 2 if kind == "ext4" else 4
        image = folder / (kind + ".img")
        allow_inline = bool(profile) and kind.startswith("btrfs")
        contents = split_libraries(files) if kind in ("btrfs-split", "btrfs-at") else files
        if create:
            make_image(kind, contents, image, "@", size)
            describe(image, contents, allow_inline, size)
        materialize(image, contents, allow_inline, size)
        print("Verified signed Arch files for", kind)


def generate(path, linux, profile="", installed=None):
    require(len(NAMES) == len(ELFS), "duplicate catalog name")
    index = INDEX_PATH.read_bytes()
    distro.digest(index, INDEX, "Arch operand index")
    annotations = json.loads(index)
    sources = {p.name: (ROOT, p) for p in ELFS}
    graphs, extra = desktop_objects(profile)
    if profile:
        import desktop
        encoded = desktop.INDEX_PATH.read_bytes()
        distro.digest(encoded, desktop.INDEX, "desktop operand index")
        positions = json.loads(encoded)
        for name, elf in extra.items():
            if elf.name in sources:
                require(sources[elf.name][1] == name and ELFS[name] == desktop.ELFS[name] and
                        annotations[elf.name] == positions[elf.name], "conflicting desktop object")
            else:
                sources[elf.name] = desktop.ROOT, name
                annotations[elf.name] = positions[elf.name]
        folder = Path("build", "objects-" + profile + "-root")
        folder.mkdir(exist_ok=True)
    if installed:
        import plan
        files, additions = installed
        if files.names is not None:
            require(set(PROGRAM_ORDER + tuple(graphs)) <= set(files.names), "incomplete Arch desktop installation")
        for graph in additions:
            for elf in graph:
                source = files.paths[elf.name]
                if elf.name in sources:
                    require(sources[elf.name][1] == source, "ambiguous installed object")
                    digest = ELFS.get(source) or desktop.ELFS.get(source)
                    if digest:
                        checked(elf.data, digest, elf.name)
                else:
                    sources[elf.name] = None, source
                    annotations[elf.name] = plan.annotations(elf)
            if graph[0].name in graphs:
                require([obj.name for obj in graphs[graph[0].name]] == [obj.name for obj in graph],
                        "installed desktop dependencies changed")
            elif graph[0].name not in PROGRAM_ORDER:
                graphs[graph[0].name] = graph
    objects = []
    ids = {}
    programs = []
    modules = []
    for program in PROGRAM_ORDER + tuple(graphs):
        graph = graphs[program] if program in graphs else closure(program)
        if program == "python3.14":
            if installed:
                graph.extend(installed[0].images[path] for path in PYTHON_EXTENSIONS if installed[0].images.get(path))
            modules = python_sources(len(programs), graph, installed[0].extension_files if installed else None)
        for elf in graph:
            if elf.name not in ids:
                ids[elf.name] = len(objects)
                args = elf, len(objects), linux, annotations[elf.name]
                objects.append(desktop.DesktopImage(*args, folder) if profile else ThreadImage(*args))
        programs.append(program_record(graph, ids))
    if installed:
        modules = installed[0].measured_modules(modules)
    files = [sources[obj.elf.name][1] for obj in objects]
    scripts = installed[0].scripts.items() if installed else ()
    write_bundle(path, linux, objects, programs, files, modules, bool(profile), scripts)


def program_record(graph, ids, *, module_start=None):
    layout = [ids[elf.name] for elf in graph]
    require(layout[1] == 1 and len(ids) <= MAX_IMAGES, "unexpected interpreter or image count")
    app = graph[0]
    names = {p.name for p in PYTHON_EXTENSIONS}
    extensions = [elf for elf in graph if elf.name in names]
    initial = len(graph) - len(extensions)
    require(not extensions or (app.name == "python3.14" and initial >= 2 and graph[initial:] == extensions),
            "unexpected extension layout")
    if module_start is not None:
        require(not extensions and 2 <= module_start < len(graph), "invalid dynamic module boundary")
        module = graph[module_start].name
        require((app.name in egl_client.VULKAN_CLIENTS and module == egl_client.VULKAN_LOADER) or
                (app.name == "nautilus" and module == TRACKER_PARSER.name) or
                (app.name == "zsh" and module == ZSH_MODULES[0] and
                 all(item.name in ZSH_MODULES for item in graph[module_start:])), "unexpected dynamic module layout")
        initial = module_start
    code = app.sections[".text"]
    require(code[3] <= app.entry < code[3] + code[5], "entry outside .text")
    return [len(layout), app.entry, code[3], code[3] + code[5], *layout,
            *([0] * (MAX_IMAGES - len(layout))), initial]


def client_resources(programs, objects):
    return [(i, path, size, bytes.fromhex(digest)) for i, record in enumerate(programs)
            if objects[record[4]].elf.name == "weston-image" for path, (size, digest) in DECORATIONS.items()]


def write_bundle(path, linux, objects, programs, files, modules=(), adjacent=False, scripts=(), *, gtk_gl=False):
    require(len(files) == len(objects) and 0 < len(programs) <= MAX_IMAGES, "invalid program table")
    extras = [(i, p, len(data), file_digests(data)) for i, p, data in modules]
    extras.extend((MAX_IMAGES, p, len(data), file_digests(data)) for p, data in scripts)
    extras.extend(client_resources(programs, objects))
    require(len(extras) <= MAX_IMAGES, "too many extra source files")
    mask, slots = egl_client.programs(objects, programs, gtk_gl=gtk_gl)
    with path.open("w") as target:
        loader = objects[1]
        adapters = loader.adapt
        loader.adapt = [".globl _bundle_ld_begin\n_bundle_ld_begin:", *adapters,
                        ".globl _bundle_ld_end\n_bundle_ld_end:"]
        try:
            emit(objects, linux, target, adjacent=adjacent)
        finally:
            loader.adapt = adapters
        print(".p2align 3\n.globl _bundle_count\n_bundle_count:\n.quad", len(programs), file=target)
        print(".globl _bundle_programs\n_bundle_programs:", file=target)
        for record in programs:
            print(".quad " + ",".join(map(str, record)), file=target)
        print(".globl _bundle_files\n_bundle_files:", file=target)
        hashes = bytearray()
        verified = 0
        for obj, source in zip(objects, files):
            name = "/" + source.as_posix()
            require(len(name) < 80 and (source in PYTHON_EXTENSIONS or all(NAME.fullmatch(part) for part in source.parts)),
                    "invalid program path")
            print(f'.quad {len(hashes)},{len(obj.elf.data)}\n.asciz "{name}"\n.space {79 - len(name)}', file=target)
            hashes.extend(file_digests(obj.elf.data))
            verified += len(obj.elf.data)
        print(".globl _bundle_extra_count\n_bundle_extra_count:\n.quad", len(extras), file=target)
        print(".globl _bundle_extras\n_bundle_extras:", file=target)
        for ordinal, p, size, digests in extras:
            name = "/" + p.as_posix()
            require(len(name) < 80 and all(NAME.fullmatch(part.lstrip("_")) and
                                          not part.startswith(".") for part in p.parts),
                    "invalid module path")
            print(".quad", ordinal, file=target)
            require(size > 0 and len(digests) == 32 * ((size + 65535) // 65536), "wrong file digest count")
            print(f'.quad {len(hashes)},{size}\n.asciz "{name}"\n.space {79 - len(name)}', file=target)
            hashes.extend(digests)
            verified += size
        print(".globl _bundle_hashes\n_bundle_hashes:", file=target)
        for offset in range(0, len(hashes), 32):
            print(".byte " + ",".join(map(str, hashes[offset:offset + 32])), file=target)
        print(".globl _bundle_hash_end\n_bundle_hash_end:", file=target)
        print(".globl _bundle_egl\n_bundle_egl:\n.byte " + ",".join(map(str, mask)), file=target)
        egl_client.names(target, slots)
    print(f"{len(programs)} executables, {len(objects)} distinct objects, {verified} bytes verified by {len(hashes)} digest bytes")
    if linux:
        print(" ".join(f"-Wl,--defsym,{o.delta}={o.data}-{o.text}" for o in objects))


if __name__ == "__main__":
    args = sys.argv[1:]
    profile = args.pop(0)[2:] if args[:1] in (["--niri"], ["--desktop"]) else ""
    source = None
    if profile == "desktop" and len(args) >= 2 and args[0] == "--pond":
        source, args = args[1], args[2:]
    if args in (["--images"], ["--materialize"]):
        roots(args[0] == "--images", profile, source)
    elif source is None and len(args) in (1, 2) and args[1:] in ([], ["--linux"]):
        generate(Path(args[0]), "--linux" in args[1:], profile)
    else:
        raise SystemExit("Use [--niri|--desktop [--pond DIR]] --images, --materialize or output.s [--linux]")
