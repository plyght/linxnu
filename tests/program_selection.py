import contextlib
import io
import struct
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
import compose
from compose import PYCONFIG, PYDOC, TRACKER_PARSER, python_files, utilities
from elf import ELFS, PYTHON_EXTENSIONS, ROOT, load, require
from installed import Files, LauncherError, MAX_REQUESTS, MissingPythonPackage, ReaderError


class Inventory:
    def __init__(self, entries, *, links=None):
        self.data = entries
        self.links = links or {}
        self.requests = []
        self.reply = io.BytesIO()

    def sendall(self, packet):
        name = packet[2:].decode("ascii")
        require(not self.reply.read() and len(name) == struct.unpack_from("<H", packet)[0], "Bad reader packet")
        self.requests.append(name)
        if name == "/usr/bin":
            data = b"".join(path[9:].encode("ascii") + b"\0" for path in self.data if path.startswith("/usr/bin/"))
        else:
            data = self.data.get(self.links.get(name, name), -2)
        if isinstance(data, int):
            self.reply = io.BytesIO(struct.pack("<q", data))
        else:
            self.reply = io.BytesIO(struct.pack("<q", len(data)) + data)

    def recv_into(self, view):
        return self.reply.readinto(view[:32768])


def rejected(action, message, kind=ValueError):
    try:
        action()
    except kind as error:
        require(message in str(error), f"Unexpected rejection {error}")
        return
    raise AssertionError(f"Expected rejection {message}")


def uncached_python(entries):
    programs = {"python3.14", PYCONFIG.name, PYDOC.name}
    selection = {name: data for name, data in entries.items() if not name.startswith("/usr/bin/") or
                 name[9:] in programs | {"bash", "dirname"}}
    selection["/usr/bin/z-last"] = entries["/usr/bin/cat"]
    extensions = {"/" + str(path) for path in PYTHON_EXTENSIONS}
    plain = {name: data for name, data in selection.items() if name not in extensions}
    with tempfile.TemporaryDirectory() as folder, patch.object(compose, "CACHE", Path(folder)):
        for name in sorted(programs):
            rejected(lambda: Files(Inventory(selection)).select(2, (name,), desktop=True),
                     "make arch-packages", MissingPythonPackage)
        for source in (selection, plain):
            files = Files(Inventory(source))
            bundle, excluded = files.select(4, desktop=True)
            require(set(excluded) == programs and all("make arch-packages" in reason for reason in excluded.values())
                    and [bundle.objects[row[4]].elf.name for row in bundle.programs] == ["bash", "dirname", "z-last"]
                    and not bundle.modules and not files.scripts,
                    "Missing Python support prevented selection of compatible programs")
        require(not any(Path(folder).iterdir()), "Selection changed the local package cache")
        (Path(folder) / Path(compose.PYTHON).name).write_bytes(b"invalid")
        rejected(lambda: Files(Inventory(selection)).select(2, ("python3.14",), desktop=True),
                 "SHA-256 mismatch for " + compose.PYTHON)


def python_scripts(source, commands):
    canonical = "/usr/bin/python3.14"
    aliases = {"/usr/bin/python": canonical, "/usr/bin/python3": canonical}
    headers = {"py-tool": b"python", "py3-tool": b"python3", "py-env": b"env python", "py3-env": b"env\tpython3"}
    scripts = {"/usr/bin/" + name: b"#!/usr/bin/" + header + b"\nimport sys\nprint(sys.argv[1:])\n"
               for name, header in headers.items()}
    entries = {**source, **scripts, "/usr/bin/env": commands["usr/bin/env"]}
    reader = Inventory(entries, links=aliases)
    files = Files(reader)
    bundle, excluded = files.select(7, tuple(headers), linux=True, desktop=True)
    require([bundle.objects[row[4]].elf.name for row in bundle.programs] == ["bash", "python3.14", "env"] and
            files.scripts == {Path(name[1:]): data for name, data in scripts.items()} and
            not set(headers) & excluded.keys() and
            all(reader.requests.count(name) == 1 for name in (*aliases, canonical)) and
            bundle.modules and {ordinal for ordinal, _, _ in bundle.modules} == {1} and
            len(files.paths) == len(bundle.ids), "Python scripts did not share the verified interpreter and modules")
    files = Files(Inventory(entries, links=aliases))
    bundle, excluded = files.select(4, desktop=True, launchers={"py3-env": False})
    require([bundle.objects[row[4]].elf.name for row in bundle.programs] == ["bash", "env", "python3.14"] and
            set(files.scripts) == {Path("usr/bin/py3-env")} and "py3-env" not in excluded and
            bundle.modules and {ordinal for ordinal, _, _ in bundle.modules} == {2},
            "Optional Python launcher did not reserve both dependencies")
    rejected(lambda: Files(Inventory(entries, links=aliases)).select(3, ("py-env",), desktop=True),
             "command limit reached for script interpreter")
    rejected(lambda: Files(Inventory(entries, links=aliases)).select(3, ("py-tool", "python3.14")),
             "require desktop selection")
    for alias, name in (("/usr/bin/python", "py-tool"), ("/usr/bin/python3", "py3-env")):
        for target in ("/usr/bin/missing", "/usr/bin/cat"):
            links = {**aliases, alias: target}
            rejected(lambda: Files(Inventory(entries, links=links)).select(4, (name,), desktop=True),
                     "alias does not match python3.14")
    for path in (canonical, "/usr/lib/libpython3.14.so.1.0"):
        for data, reason in ((-2, "missing Python interpreter component"), (source["/usr/bin/cat"], "SHA-256 mismatch")):
            changed = {**entries, path: data}
            rejected(lambda: Files(Inventory(changed, links=aliases)).select(3, ("py-tool",), desktop=True), reason)
    missing = {name: data for name, data in entries.items() if name != "/usr/bin/env"}
    rejected(lambda: Files(Inventory(missing, links=aliases)).select(4, ("py-env",), desktop=True),
             "missing installed helper env")
    changed = {**entries, "/usr/bin/env": b"#!/bin/sh\nexit 0\n"}
    rejected(lambda: Files(Inventory(changed, links=aliases)).select(4, ("py-env",), desktop=True),
             "expected an installed helper executable env")
    duplicate = {**entries, "/usr/bin/renamed": entries[canonical]}
    rejected(lambda: Files(Inventory(duplicate, links=aliases)).select(4, ("renamed", "py-tool"), desktop=True),
             "duplicate installed Python interpreter")
    for header in (b"python3 -I", b"python3.13", b"python3\r", b"env python -m", b"env python3.14", b"env -S python"):
        changed = {**entries, "/usr/bin/py-tool": b"#!/usr/bin/" + header + b"\npass\n"}
        rejected(lambda: Files(Inventory(changed, links=aliases)).select(4, ("py-tool",), desktop=True), "unsupported")


def python_commands(source, commands):
    scripts = python_files(True, extensions=True)
    entries = {**source, "/usr/bin/dirname": commands["usr/bin/dirname"],
               **{"/" + str(path): scripts[path][1] for path in (PYCONFIG, PYDOC, *PYTHON_EXTENSIONS)}}
    uncached_python(entries)
    python_scripts(source, commands)
    request = (PYDOC.name, PYCONFIG.name, "python3.14", "dirname")
    files = Files(Inventory(entries))
    bundle, excluded = files.select(5, request, linux=True, desktop=True)
    measured = files.measured_modules(bundle.modules)
    expected = {p for p, (_, data) in scripts.items() if data and p.suffix == ".py"}
    require(not set(request) & excluded.keys() and set(files.scripts) == {PYDOC, PYCONFIG} and
            len(measured) == len(expected) and {p for _, p, _ in measured} == expected,
            "missing or duplicated Python script dependencies")
    record = next(row for row in bundle.programs if row[4] == bundle.ids["python3.14"])
    tail = record[4 + record[-1]:4 + record[0]]
    require(tail == [bundle.ids[p.name] for p in PYTHON_EXTENSIONS], "wrong delayed extension list")
    plain = Files(Inventory(source)).programs(("bash", "python3.14"))
    require(len(plain[1]) == record[-1], "missing extensions changed the mandatory startup set")
    extension = next(p for p in PYTHON_EXTENSIONS if p.name.startswith("_json."))
    rejected(lambda: files.read(Path("usr/lib") / extension.name), "invalid Linux image path")
    altered = {**entries, "/" + str(extension): scripts[extension][1][:-1] + b"!"}
    rejected(lambda: Files(Inventory(altered)).select(5, request), "Python extension differs from signed release")
    rejected(lambda: Files(Inventory(entries)).select(2, (PYDOC.name,)), "include python3.14")
    rejected(lambda: Files(Inventory(entries)).select(2, (PYCONFIG.name,)), "include dirname")
    renamed = {**entries, "/usr/bin/other": scripts[PYDOC][1]}
    rejected(lambda: Files(Inventory(renamed)).select(3, ("other", "python3.14")), "unapproved Python command")
    changed = {**entries, "/" + str(PYDOC): scripts[PYDOC][1][:-1] + b" "}
    rejected(lambda: Files(Inventory(changed)).select(5, request), "differs from signed release")
    for name in ("/usr/bin/python3.14", "/usr/lib/libpython3.14.so.1.0"):
        changed = {**entries, name: entries["/usr/bin/cat"]}
        rejected(lambda: Files(Inventory(changed)).select(5, request), "SHA-256 mismatch for " + Path(name).name)


def zsh_commands(source, cat):
    module = "/usr/lib/zsh/5.9.3/zsh/zle.so"
    version = b"\0/usr/lib/zsh/5.9.3\0"
    for value in (b"", b"\0/usr/lib/zsh/../../bin\0", version + b"\0/usr/lib/zsh/5.10\0", version):
        reader = Inventory({**source, "/usr/bin/zsh": cat + value})
        files = Files(reader)
        bundle, _ = files.select(2, ("zsh",), desktop=True)
        require((module in reader.requests) == (value == version) and bundle.programs[1][-1] == bundle.programs[1][0],
                "unexpected Zsh module selection")
    replaced = {**source, "/usr/bin/zsh": cat + version, module: cat}
    rejected(lambda: Files(Inventory(replaced)).select(2, ("zsh",), desktop=True),
             "unsupported Zsh module dependencies")


def personal_commands(source, cat, commands):
    def entry(stem, name, terminal=False):
        data = f"[Desktop Entry]\nType=Application\nName=Launch\nExec={name}\nTerminal={str(terminal).lower()}\n"
        return struct.pack("<BH", len(stem), len(data)) + stem.encode() + data.encode()

    system = "/usr/share/applications"
    personal = "~/.local/share/applications"
    resources = {**source, "/usr/bin/fish": cat, "/usr/bin/foot": cat, "/usr/bin/a": cat,
                 "/usr/bin/uname": commands["usr/bin/uname"], "/usr/bin/mkdir": commands["usr/bin/mkdir"],
                 system: entry("a", "a"), personal: entry("org.example.Console", "/usr/bin/fish", True)}
    direct = Inventory(resources)
    require(Files(direct).launchers() == {"a": False} and direct.requests == ["/usr/bin", system],
            "Inspected personal launchers without a selected account")
    user = Inventory(resources)
    selected = Files(user, user="linxnu").select_desktop(5, discover=True)
    require(selected.launchers == {"a": False, "fish": True} and
            set(selected.names) == {"bash", "foot", "fish", "uname", "mkdir"} and
            user.requests[:3] == ["/usr/bin", system, personal],
            "The account's terminal app lost its terminal or startup tools to a system launcher")
    explicit = Files(Inventory(resources), user="linxnu").select_desktop(4, ("cat",), discover=True)
    require(set(explicit.names) == {"bash", "cat", "foot", "fish"}, "Personal launcher displaced a required command")
    limited = Files(Inventory(resources | {personal: -13}), user="linxnu")
    rejected(limited.launchers, "--no-installed-apps", LauncherError)
    malformed = Files(Inventory(resources | {personal: b"bad"}), user="linxnu")
    rejected(malformed.launchers, "Invalid desktop record", ReaderError)


def shared_failures(source, cat):
    cases = (("libz.so.9", "missing approved dependency libz.so.9"),
             ("libx.so.0", "reader status -8"), ("libq.so.5", "ET_DYN"))
    entries = {**source, "/usr/bin/cat": cat, "/usr/bin/z-last": cat,
               "/usr/lib/libx.so.0": -8, "/usr/lib/libq.so.5": cat[:20] + bytes(64)}
    for index, (library, _) in enumerate(cases):
        program = cat.replace(b"libc.so.6", library.encode("ascii"))
        entries.update({f"/usr/bin/a{index}{n:03}": program for n in range(850)})
    reader = Inventory(entries)
    files = Files(reader)
    bundle, excluded = files.select(3, linux=True, desktop=True)
    require([bundle.objects[row[4]].elf.name for row in bundle.programs] == ["bash", "cat", "z-last"] and
            len(excluded) == 2550 and files.requests < MAX_REQUESTS, "Shared failures exhausted the reader")
    require(reader.requests.index("/usr/bin/cat") < reader.requests.index("/usr/bin/a0000") <
            reader.requests.index("/usr/bin/z-last"), "Lost desktop priority or compatible fallback")
    for index, (library, reason) in enumerate(cases):
        require(reader.requests.count("/usr/lib/" + library) == 1 and
                all(reason in excluded[f"a{index}{n:03}"] for n in range(850)),
                "Repeated lookup or wrong exclusion for " + library)
    require(files.bytes == sum(len(obj.elf.data) for obj in bundle.objects) and len(files.paths) == len(bundle.objects),
            "Rejected dependencies entered the command bundle")


def exercise():
    source = {"/" + str(path): load(ROOT / path, digest).data for path, digest in ELFS.items()}
    source["/bin/sh"] = source["/usr/bin/bash"]
    source["/lib/ld-linux-aarch64.so.1"] = source["/usr/lib/ld-linux-aarch64.so.1"]
    commands = utilities()
    python_commands(source, commands)
    app = Path("usr/bin/cat")
    cat = load(ROOT / app, ELFS[app])
    rejected(lambda: Files(Inventory({})).tracker_parser([]), "missing installed TinySPARQL parser")
    zsh_commands(source, cat.data)
    personal_commands(source, cat.data, commands)
    shells = Files(Inventory({**source, "/usr/bin/fish": cat.data, "/usr/bin/uname": commands["usr/bin/uname"],
                              "/usr/bin/env": commands["usr/bin/env"], "/usr/bin/mkdir": commands["usr/bin/mkdir"]}))
    require(set(shells.select_desktop(4, ("fish",)).names) == {"bash", "fish", "uname", "mkdir"},
            "Fish startup needs uname and mkdir")
    wrong_parser = Files(Inventory({"/" + str(TRACKER_PARSER): cat.data}))
    rejected(lambda: wrong_parser.tracker_parser([]), "SHA-256 mismatch for " + TRACKER_PARSER.name)
    relocation = bytearray(cat.data)
    struct.pack_into("<I", relocation, cat.sections[".rela.dyn"][4] + 8, 1)
    source.update({
        "/usr/bin/env": commands["usr/bin/env"],
        "/usr/bin/a-bad": b"x" * 64,
        "/usr/bin/a-dependency": cat.data.replace(b"libc.so.6", b"libz.so.9"),
        "/usr/bin/a-rela": bytes(relocation),
        "/usr/bin/a-script": b"#!/usr/bin/env bash\nexit 12\n",
        "/usr/bin/a-status": -13,
    })
    source.update({f"/usr/bin/z{n}": cat.data for n in range(512)})
    rejected(Files(Inventory(source)).discovered, "empty or duplicate program list")
    rejected(lambda: Files(Inventory(source)).select(1, ("cat",)), "exceed the selection limit")
    rejected(lambda: Files(Inventory(source)).select(2, ("no-such-command",)), "missing from inventory")
    rejected(lambda: Files(Inventory(source)).select(2, ("a-dependency",)), "missing approved dependency")
    rejected(lambda: Files(Inventory({**source, "/bin/sh": cat.data})).select(1), "must match /bin/sh")
    for reverse in (False, True):
        reader = Inventory(dict(reversed(source.items())) if reverse else source)
        files = Files(reader)
        bundle, excluded = files.select(5, ("lua",), linux=not reverse)
        names = [bundle.objects[record[4]].elf.name for record in bundle.programs]
        require(names == ["bash", "lua", "env", "cat"] and list(files.scripts) == [Path("usr/bin/a-script")],
                "Wrong priority or script selection")
        require(set(files.inventory()) - excluded.keys() == set(names) | {"a-script"}, "Unreported candidate")
        require("ET_DYN" in excluded["a-bad"] and "libz.so.9" in excluded["a-dependency"] and
                "unsupported RELA" in excluded["a-rela"] and "status -13" in excluded["a-status"],
                "Wrong exclusion reason")
        require(all(excluded[f"z{n}"] == "command limit reached" for n in range(512)) and
                not any(path.startswith("/usr/bin/z") for path in reader.requests), "Unbounded command reads")
        require(len(files.paths) == len(bundle.objects) == len(bundle.ids) and
                all(bundle.ids[obj.elf.name] == i for i, obj in enumerate(bundle.objects)) and
                files.bytes == sum(len(obj.elf.data) for obj in bundle.objects) + sum(map(len, files.scripts.values())),
                "Rejected command polluted the bundle")
        require(reader.requests.count("/usr/lib/libc.so.6") == 1 and
                reader.requests.count("/usr/bin") == 1, "Accepted objects or directory read twice")
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            output = Path(folder, "commands.s")
            bundle.write(files, output)
            data = output.read_bytes()
            require(data.index(b"\nLsite_img0_") < data.index(b"\n.globl _distro_ld\n") and
                    b"/usr/bin/a-script" in data and b"/usr/bin/a-rela" not in data,
                    "Adapters separated from code or the wrong commands were emitted")
    small = {name: data for name, data in source.items() if not name.startswith("/usr/bin/") or name == "/usr/bin/bash"}
    shared_failures(small, cat.data)
    common = ("cut", "sort", "uniq", "wc", "tr", "tee", "realpath", "base64")
    mixed = {**small, **{"/usr/bin/" + name: commands["usr/bin/" + name] for name in common},
             "/usr/bin/aaa": cat.data, "/usr/bin/zzz": cat.data}
    tools, skipped = Files(Inventory(mixed)).select(10, ("zzz",), linux=True, desktop=True)
    require([tools.objects[row[4]].elf.name for row in tools.programs] == ["bash", "zzz", *common] and
            skipped == {"aaa": "command limit reached"}, "Alphabetical fallback displaced common shell tools")
    rejected(Files(Inventory({**small, "/usr/bin/a-bad": b"x" * 64})).discovered, "ET_DYN")
    rejected(lambda: Files(Inventory({**small, "/usr/bin/error": -5})).select(2), "status -5", ReaderError)
    rejected(lambda: Files(Inventory({**small, "/usr/bin/short": 0})).select(2), "invalid file size", ReaderError)
    rejected(lambda: Files(Inventory({**small, "/usr/bin/broken": 12})).select(2), "disconnected", ReaderError)
    reader = Inventory({**small, **{f"/usr/bin/missing{i}": -2 for i in range(4200)}})
    files = Files(reader)
    bundle, excluded = files.select(2)
    require(len(reader.requests) == MAX_REQUESTS and len(excluded) == 4200 and len(bundle.programs) == 1 and
            any("request limit" in message for message in excluded.values()), "Lost reader termination budget")
    large = bytearray(cat.data)
    struct.pack_into("<Q", large, 64 + 56 * cat.ph.index(cat.rw) + 40, 32 << 20)
    roomy = {**small, "/usr/bin/cat": cat.data, **{f"/usr/bin/a{i}": bytes(large) for i in range(8)}}
    bundle, excluded = Files(Inventory(roomy)).select(10)
    require(excluded == {"a7": "combined ELF mapping limit reached"} and len(bundle.programs) == 9 and
            "cat" in bundle.ids, "A large mapping prevented a smaller compatible program from fitting")
    print("PASS bounded ARM64 command selection, adaptation failures, stable priorities and complete exclusion reports")


if __name__ == "__main__":
    exercise()
