import argparse
import contextlib
import copy
import re
import shlex
import socket
import struct
import tempfile
from pathlib import Path

import alsa
import fm_launch
import gtk_icons
import sqlite_wal
import vim_timeout
from catalog import ELFS
from compose import (BUS_CLIENTS, PYCONFIG, PYDOC, TRACKER_PARSER, ZSH_MODULES, ThreadImage, UTILITIES,
                     client_resources, generate, program_record, python_files, python_sources, write_bundle)
from egl_client import (LINKED_VULKAN, VULKAN_CLIENTS, VULKAN_LOADER, WAYLAND_CLIENT,
                        check_programs, linked_vulkan, needs_egl)
from elf import Elf, MAX_FILE, MAX_IMAGES, MAX_PLAN, NAME, PYTHON_EXTENSIONS, mapped_size, require, resolve
from fetch import checked
from plan import annotations
from session import launch, root_handles, root_image
from applications import MAX_INVENTORY, MAX_LAUNCHERS, X11_SUPPORT, desktop_inventory, desktop_limit, x11_client

MAX_REQUESTS = 4095


class ReaderError(ValueError):
    pass


class MissingPythonPackage(ValueError):
    pass


class LauncherError(ValueError):
    pass


def launcher_records(data):
    records = {}
    pos = 0
    while pos < len(data):
        if len(data) - pos < 3 or len(records) >= MAX_LAUNCHERS:
            raise ReaderError("Invalid desktop inventory")
        length, size = struct.unpack_from("<BH", data, pos)
        pos += 3
        name = data[pos:pos + length]
        pos += length
        if not name.isascii() or pos + size > len(data):
            raise ReaderError("Invalid desktop record")
        stem = name.decode("ascii")
        if not NAME.fullmatch(stem) or size > desktop_limit(stem):
            raise ReaderError("Invalid desktop record")
        if stem in records:
            raise ReaderError("Duplicate desktop identifier")
        records[stem] = data[pos:pos + size]
        pos += size
    return records


def cached_python(*, scripts=False, extensions=False):
    try:
        return python_files(scripts, extensions=extensions)
    except FileNotFoundError as error:
        raise MissingPythonPackage("Python support needs the signed Arch package in the local cache. "
                                   "Run make arch-packages before retrying.") from error


def receive(sock, size):
    data = bytearray(size)
    view = memoryview(data)
    while view:
        count = sock.recv_into(view)
        if count <= 0:
            raise ReaderError("Linux image reader disconnected")
        view = view[count:]
    return bytes(data)


class Files:
    def __init__(self, sock, *, user=None):
        self.sock = sock
        self.user = user
        self.personal_launchers = set()
        self.images = {}
        self.unavailable = {}
        self.script_data = {}
        self.scripts = {}
        self.python = {}
        self.python_aliases = {}
        self.extension_files = {}
        self.paths = {}
        self.bytes = 0
        self.names = None
        self.requests = 0
        self.released = False

    def request(self, name):
        require(self.requests < MAX_REQUESTS, "Linux image reader request limit reached")
        self.requests += 1
        self.sock.sendall(struct.pack("<H", len(name)) + name)
        return struct.unpack("<q", receive(self.sock, 8))[0]

    def inventory(self):
        if self.names is None:
            size = self.request(b"/usr/bin")
            require(0 <= size <= 1 << 20, "invalid executable directory size")
            data = receive(self.sock, size)
            items = data.decode("ascii").split("\0")
            require(not items.pop() and len(items) <= 16384 and len(set(items)) == len(items) and
                    all(NAME.fullmatch(name) for name in items), "invalid executable directory")
            self.names = tuple(sorted(items))
        return self.names

    def launcher_directory(self, path):
        size = self.request(path)
        if size == -13:
            if path.startswith(b"~"):
                raise LauncherError("Cannot safely list the selected Linux account’s launchers. Check the account "
                                    "and home or retry with --no-installed-apps and --require.")
            raise LauncherError("Cannot safely list installed launchers within the size limits. "
                                "Retry with --no-installed-apps and select programs with --require.")
        if not 0 <= size <= MAX_INVENTORY:
            raise ReaderError("Invalid desktop inventory size")
        return launcher_records(receive(self.sock, size))

    def launchers(self):
        programs = self.inventory()
        records = self.launcher_directory(b"/usr/share/applications")
        personal = self.launcher_directory(b"~/.local/share/applications") if self.user else {}
        matches, self.personal_launchers = desktop_inventory(records, programs, personal=personal)
        return {name: entry[0] for name, entry in matches.items()}

    def discovered(self):
        names = self.inventory()
        require("bash" in names, "Arch Bash missing from the Linux image")
        return self.programs(["bash", *(name for name in names if name != "bash")])

    def read(self, path):
        require(path.parts and not path.is_absolute() and
                (path in PYTHON_EXTENSIONS or all(NAME.fullmatch(p) for p in path.parts)),
                "invalid Linux image path")
        name = ("/" + path.as_posix()).encode("ascii")
        require(len(name) < 80, "Linux image path too long")
        size = self.request(name)
        if size == -2:
            self.unavailable[path] = None
            return None
        if size < 0:
            reason = {-8: "short read or unsupported file header", -13: "access, file type, mode, size or read budget",
                      -18: "path crosses a mount", -20: "invalid directory", -40: "invalid symbolic link"}
            if size not in reason:
                raise ReaderError(f"Linux image reader failed for {path} with status {size}")
            self.unavailable[path] = f"{path} ({reason[size]}, reader status {size})"
            raise ValueError(self.unavailable[path])
        if not 0 < size <= MAX_FILE:
            raise ReaderError("invalid file size from Linux image reader")
        data = receive(self.sock, size)
        require(size >= 64 or (path.parent == Path("usr/bin") and data.startswith(b"#!")), "short ELF image")
        return data

    def __contains__(self, path):
        if path not in self.images:
            if path in self.unavailable:
                reason = self.unavailable[path]
                if reason is None:
                    return False
                raise ValueError(reason)
            data = self.read(path)
            image = None
            if data is not None:
                self.bytes += len(data)
                require(self.bytes <= MAX_PLAN, "installed objects too large")
                if path.parent == Path("usr/bin") and data.startswith(b"#!"):
                    require(b"\0" not in data and len(self.script_data) < MAX_IMAGES, "invalid installed script")
                    self.script_data[path] = data
                else:
                    require(path.name not in self.paths, "ambiguous installed library")
                    require(len(self.paths) < MAX_IMAGES, "too many installed objects")
                    if path in PYTHON_EXTENSIONS:
                        if not self.extension_files:
                            self.extension_files = cached_python(extensions=True)
                        require(data == self.extension_files[path][1],
                                "Python extension differs from signed release " + path.name)
                    try:
                        image = Elf(path.name, data, extension=path)
                    except ValueError as error:
                        self.unavailable[path] = f"{path} ({error})"
                        raise ValueError(self.unavailable[path]) from error
                    self.paths[path.name] = path
            self.images[path] = image
        return self.images[path] is not None

    def measured_modules(self, modules):
        if PYDOC not in self.scripts:
            return modules
        seen = {path for _, path, _ in modules}
        extra = [(MAX_IMAGES + 1, path, data) for path, (_, data) in self.python.items()
                 if data and path.parent != PYDOC.parent and path not in seen]
        return [*modules, *extra]

    def python_interpreter(self):
        for part in (Path("usr/bin/python3.14"), Path("usr/lib/libpython3.14.so.1.0")):
            require(part in self, "missing Python interpreter component " + str(part))
            checked(self.images[part].data, ELFS[part], part.name)

    def python_script(self, name, alias, names, helpers):
        require(helpers is not None, "installed Python scripts require desktop selection")
        require(name not in ("python", "python3", "python3.14", "env"),
                "expected an installed helper executable " + name)
        self.python_interpreter()
        if alias not in self.python_aliases:
            path = Path("usr/bin", alias.decode("ascii"))
            self.python_aliases[alias] = self.read(path) == self.images[Path("usr/bin/python3.14")].data
        require(self.python_aliases[alias], "installed Python alias does not match python3.14")
        if "python3.14" not in names and "python3.14" not in helpers:
            helpers.append("python3.14")

    def python_extensions(self, graph):
        selected = [path for path in PYTHON_EXTENSIONS if path in self]
        if not selected:
            return
        self.python_interpreter()
        initial = {elf.name for elf in graph[1:]}
        for path in selected:
            module = self.images[path]
            require(not module.interp and not module.soname and not module.runpath and
                    set(module.needed) <= initial, "unsupported Python extension dependencies")
            graph.append(module)
        require(sum(map(mapped_size, graph)) <= MAX_PLAN, "extension mapping limit reached")

    def module_libraries(self, graph, libraries):
        included = {elf.name for elf in graph}
        for library in libraries:
            if library in included:
                continue
            path = Path("usr/lib", library)
            for elf in resolve(path, self, self.images.__getitem__, library=True):
                if elf.name not in included:
                    require(not elf.interp and self.paths[elf.name].parent == path.parent,
                            "unexpected module path or interpreter")
                    graph.append(elf)
                    included.add(elf.name)

    def zsh_modules(self, graph):
        versions = set(re.findall(rb"\0/usr/lib/zsh/([0-9]{1,3}(?:\.[0-9]{1,3}){1,3})\0", graph[0].data))
        if len(versions) != 1:
            return None
        base = Path("usr/lib/zsh", versions.pop().decode("ascii"), "zsh")
        if base / ZSH_MODULES[0] not in self:
            return None
        initial = {elf.name for elf in graph[1:]}
        start = len(graph)
        for name in ZSH_MODULES:
            path = base / name
            if path in self:
                module = self.images[path]
                require(not module.interp and not module.soname and not module.runpath and
                        set(module.needed) <= initial, "unsupported Zsh module dependencies")
                graph.append(module)
        return start

    def tracker_parser(self, graph):
        require(TRACKER_PARSER in self, "missing installed TinySPARQL parser")
        parser = self.images[TRACKER_PARSER]
        checked(parser.data, "0a8f5073b81ec7c323ca912ec458a5d70264d62ce868e93623cf8cf0226b7666", parser.name)
        require(not parser.interp and not parser.soname and not parser.runpath and
                all(item.name != parser.name for item in graph), "unexpected TinySPARQL parser")
        graph.append(parser)
        self.module_libraries(graph, parser.needed)

    def command(self, name, names, first, scripts, *, helpers=None):
        path = Path("usr/bin", name)
        if path not in self:
            require(first and path in self.script_data, "missing installed executable " + name)
            data = self.script_data[path]
            line, newline, _ = data[:256].partition(b"\n")
            require(newline, "invalid installed script header")
            header = line[2:].strip(b" \t")
            interpreter, _, argument = header.replace(b"\t", b" ").partition(b" ")
            argument = argument.lstrip(b" ")
            if interpreter == b"/usr/bin/env":
                require(argument in (b"bash", b"sh", b"python", b"python3") and name != "env",
                        "unsupported env interpreter")
                if "env" in names:
                    require(Path("usr/bin/env") in self, "expected an installed helper executable env")
                else:
                    require(helpers is not None, "include env with installed env scripts")
                    if "env" not in helpers:
                        helpers.append("env")
            if path in (PYDOC, PYCONFIG) or header == b"/usr/bin/python3.14":
                require(path in (PYDOC, PYCONFIG) and name in self.inventory(), "unapproved Python command")
                if not self.python:
                    self.python = cached_python(scripts=True)
                require(data == self.python[path][1], "installed Python command differs from signed release")
                if path == PYDOC:
                    require("python3.14" in names and "python3.14" in self.inventory(), "include python3.14 with pydoc3.14")
                    self.python_interpreter()
                else:
                    require("dirname" in names, "include dirname with python3.14-config")
            elif header in (b"/usr/bin/python", b"/usr/bin/python3"):
                self.python_script(name, header.rsplit(b"/", 1)[1], names, helpers)
            elif interpreter == b"/usr/bin/env":
                if argument in (b"python", b"python3"):
                    self.python_script(name, argument, names, helpers)
            else:
                require(interpreter in (b"/bin/sh", b"/bin/bash", b"/usr/bin/sh", b"/usr/bin/bash"),
                        "unsupported script interpreter")
            scripts[path] = data
            return None
        graph = resolve(path, self, self.images.__getitem__)
        if first is None:
            require(self.read(Path("bin/sh")) == graph[0].data, "first program must match /bin/sh")
            interp = Path(graph[0].interp[1:])
            if self.paths[graph[1].name] != interp:
                require(self.read(interp) == graph[1].data, "interpreter paths disagree")
        else:
            require(graph[1] is first[1] and graph[0].interp == first[0].interp,
                    "incompatible installed interpreters")
        if name == "python3.14":
            self.python_extensions(graph)
        return graph

    def programs(self, names, *, helpers=None):
        require(len(set(names)) == len(names) and 0 < len(names) <= MAX_IMAGES,
                "empty or duplicate program list")
        require(all(NAME.fullmatch(name) for name in names), "expected program basenames")
        graphs = []
        scripts = {}
        for name in names:
            graph = self.command(name, names, graphs[0] if graphs else None, scripts, helpers=helpers)
            if graph:
                graphs.append(graph)
        self.scripts = scripts
        return graphs

    def select(self, limit, required=(), linux=False, *, desktop=False, profile=None, launchers=None):
        require(1 <= limit <= MAX_IMAGES, "invalid command limit")
        require(not self.images, "selection needs a fresh image reader")
        require(len(set(required)) == len(required), "duplicate required command")
        names = ["bash", *(name for name in required if name != "bash")]
        require(len(names) <= limit, "required commands exceed the selection limit")
        available = self.inventory()
        for name in names:
            require(name in available, "required command missing from inventory " + name)
        dependencies = [] if desktop else None
        graphs = self.programs(names, helpers=dependencies)

        def helper_graphs(helpers):
            result = []
            for helper in helpers:
                require(helper in available, "missing installed helper " + helper)
                graph = self.command(helper, names, graphs[0], self.scripts)
                require(graph, "expected an installed helper executable " + helper)
                result.append(graph)
            return result

        if dependencies:
            require(len(names) + len(dependencies) <= limit, "command limit reached for script interpreter")
            graphs.extend(helper_graphs(dependencies))
            names.extend(dependencies)
        bundle = Bundle(linux, adjacent=True, desktop=desktop, profile=profile)

        def include(target, graph):
            require(desktop or not needs_egl(graph), f"{graph[0].name} requires the Wayland EGL desktop build")
            if desktop:
                for record in target.programs:
                    previous = target.objects[record[4]].elf
                    if "python3.14" in (previous.name, graph[0].name):
                        require(previous.data != graph[0].data, "duplicate installed Python interpreter")
            module_start = None
            if graph[0].name in VULKAN_CLIENTS or linked_vulkan(graph[0]):
                require(desktop and graph[0].name in required, "Vulkan requires explicit desktop selection")
                if graph[0].name not in LINKED_VULKAN and not linked_vulkan(graph[0]):
                    module_start = len(graph)
                    require(all(elf.name != VULKAN_LOADER for elf in graph),
                            "expected a dynamically loaded Vulkan library")
                    self.module_libraries(graph, (VULKAN_LOADER, WAYLAND_CLIENT))
            elif desktop and graph[0].name == "nautilus" and any(elf.name == "libtinysparql-3.0.so.0" for elf in graph):
                module_start = len(graph)
                self.tracker_parser(graph)
            elif desktop and graph[0].name == "zsh":
                module_start = self.zsh_modules(graph)
            size = sum(mapped_size(obj.elf) for obj in target.objects)
            size += sum(mapped_size(elf) for elf in graph if elf.name not in target.ids)
            require(size <= MAX_PLAN, "combined ELF mapping limit reached")
            target.add(graph, self, module_start=module_start)

        for graph in graphs:
            include(bundle, graph)
        excluded = {}

        def graphical_x11(graph):
            return (launchers and launchers.get(graph[0].name) is False and
                    x11_client(elf.name for elf in graph))

        def optional(name=None):
            nonlocal bundle
            saved = self.images.copy(), self.paths.copy(), self.script_data.copy(), self.scripts.copy(), self.bytes
            try:
                helpers = []
                graph = None
                if name is not None:
                    graph = self.command(name, names, graphs[0], self.scripts, helpers=helpers if desktop else None)
                target = bundle
                if name is None or (graph and graphical_x11(graph)):
                    helpers = [helper for helper in X11_SUPPORT if helper not in names]
                    require(len(names) + len(helpers) + bool(name) <= limit, "command limit reached for X11")
                    for helper in X11_SUPPORT:
                        path = Path("usr/bin", helper)
                        require(helper in available and path not in self.scripts and path not in self.unavailable,
                                "missing installed X11 support " + helper)
                elif helpers:
                    require(len(names) + len(helpers) + 1 <= limit, "command limit reached for script interpreter")
                if helpers:
                    target = copy.copy(bundle)
                    target.objects = bundle.objects.copy()
                    target.programs = bundle.programs.copy()
                    for dependency in helper_graphs(helpers):
                        include(target, dependency)
                if graph:
                    include(target, graph)
                elif name:
                    require(len(self.scripts) + len(self.measured_modules(target.modules)) +
                            len(client_resources(target.programs, target.objects)) <= MAX_IMAGES,
                            "too many extra source files")
                bundle = target
                names.extend(helpers)
                if name:
                    names.append(name)
            except ReaderError:
                raise
            except ValueError as error:
                self.images, self.paths, self.script_data, self.scripts, self.bytes = saved
                if name:
                    excluded[name] = str(error)

        if any(graphical_x11(graph) for graph in graphs):
            optional()
        priority = ("env", "niri", "foot", "wayland-info", *BUS_CLIENTS, "cat", "ls", "stat", "mkdir", "cp", "mv",
                    "sync", "sed", "grep", "mg", "nnn", "nano", "head", "tail", "rm", "rmdir", "df", "du", "uname",
                    "date", "ln", "chmod", "cksum", "whoami", "python3.14", "id", "pwd", "touch", "cut", "sort",
                    "uniq", "wc", "tr", "tee", "find", "readlink", "realpath", "basename", "dirname", "mktemp",
                    "vim", "less", "diff", "gzip", "tar", "curl", "file", "which", "sleep", "nproc", "printenv",
                    "seq", "gawk", "xargs", "od", "printf", "base64", *UTILITIES) if desktop else ("env",)
        if launchers:
            apps = []
            for personal in (True, False):
                group = [name for name in launchers if (name in self.personal_launchers) == personal]
                apps.extend(name for name in group if not launchers[name])
                terminals = [name for name in group if launchers[name]]
                if terminals and "foot" in available:
                    apps.extend(("foot", *terminals))
                    if "fish" in terminals:
                        apps.extend(("uname", "mkdir"))
            priority = (*apps, *priority)
        if desktop and "fish" in required:
            priority = ("uname", "mkdir", *priority)
        order = {name: i for i, name in enumerate(dict.fromkeys(priority))}
        for name in sorted(set(available) - set(names),
                           key=lambda item: (item == PYDOC.name, order.get(item, len(order)), item)):
            if name in names:
                continue
            if name in VULKAN_CLIENTS:
                excluded[name] = "Vulkan requires explicit desktop selection"
                continue
            if len(names) == limit:
                excluded[name] = "command limit reached"
                continue
            if self.requests == MAX_REQUESTS:
                excluded[name] = "Linux image reader request limit reached"
                continue
            optional(name)
        return bundle, excluded

    def select_desktop(self, limit, required=(), *, linux=False, profile=None, discover=False, gtk_gl=False):
        launchers = self.launchers() if discover else {}
        bundle, excluded = self.select(limit, required, linux, desktop=True, profile=profile, launchers=launchers)
        if gtk_gl is not False:
            try:
                bundle.gtk_gl = check_programs(bundle.objects, bundle.programs, gtk_gl=gtk_gl)
            except ValueError as error:
                if gtk_gl is None:
                    raise LauncherError("Could not prepare OpenGL ES for this combination of apps. "
                                        "Repeat setup with --gtk-cpu to keep GTK on software rendering.") from error
                raise LauncherError("--gtk-gl needs a supported GTK 4 Wayland app and compatible graphics libraries. "
                                    "Select a matching app or repeat setup without --gtk-gl.") from error
            bundle.egl |= bundle.gtk_gl
        return DesktopSelection(self, bundle, excluded, launchers)

    def report(self, count, excluded=None):
        if excluded is not None:
            for name in self.names:
                print(f"Excluded {name} ({excluded[name]})" if name in excluded else f"Selected {name}")
        scripts = "1 script" if len(self.scripts) == 1 else f"{len(self.scripts)} scripts"
        print(f"Resolved {count} commands, {scripts}, {len(self.paths)} distinct ELF objects and {self.bytes} bytes")


@contextlib.contextmanager
def mounted(command, image, selection=None, *, attached_fd=None, direct=False, user=None):
    handles = root_handles(image, selection, attached_fd=attached_fd, direct=direct)
    with reader(command, handles, b" direct partition reads" if direct else None, user=user) as files:
        yield files


@contextlib.contextmanager
def reader(command, handles, evidence=None, *, report=None, user=None):
    if user is not None:
        require(user != "root" and re.fullmatch("[a-z_][a-z_0-9-]{0,31}", user), "Expected a non-root Linux username")
        command = [*command, "--user", user]
    client, server = socket.socketpair()
    with client, server, tempfile.TemporaryFile() as errors, handles as (fds, env), launch(
            command, stdin=server, stdout=server, stderr=errors, pass_fds=fds, env=env) as process:
        server.close()
        client.settimeout(45)
        files = Files(client, user=user)
        try:
            yield files
        finally:
            try:
                client.sendall(b"\0\0")
                client.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            client.close()
            code = process.wait(timeout=30)
            errors.seek(0)
            log = errors.read(16384)
            if report is not None:
                report(code, log)
        require(code == 0 and log.count(b" unmounted, ") == 1 and
                (not evidence or log.count(evidence) == 1),
                "Linux image inspection failed to unmount cleanly")
    files.released = True


class DesktopSelection:
    def __init__(self, files, bundle, excluded, launchers):
        self.files = files
        self.bundle = bundle
        self.excluded = excluded
        self.launchers = launchers
        self.names = tuple(name for name in files.names if name not in excluded)
        self.egl = bundle.egl

    def write(self, path, *, verbose=True):
        require(self.files.released, "Desktop selection requires a clean reader release")
        require(path.absolute().parent == Path.cwd() / "build" and path.suffix == ".s" and NAME.fullmatch(path.stem),
                "Expected a desktop assembly file in build")
        path = Path("build", path.name)
        require(not any(p.is_symlink() for p in (path.parent, path, path.with_suffix(".parts"))),
                "Redirected desktop output")
        self.files.report(len(self.bundle.programs), self.excluded if verbose else None)
        print("Selected graphics", "EGL" if self.egl else "Wayland")
        if self.bundle.gtk_gl:
            print("Selected GTK 4 GLES")
        if self.bundle.vulkan:
            print("Selected Vulkan")
        if gtk_icons.prepare(self.bundle.objects, self.bundle.programs):
            print("Selected GTK icons")
        if sqlite_wal.prepare(self.bundle.objects):
            print("Selected SQLite WAL index")
        for manager in fm_launch.prepare(self.bundle.objects, self.bundle.programs):
            print("Selected", manager)
        if alsa.prepare(self.bundle.objects, self.bundle.programs):
            print("Selected ALSA playback")
        if vim_timeout.prepare(self.bundle.objects, self.bundle.programs):
            print("Selected Vim timeout")
        self.bundle.write(self.files, path)


class Bundle:
    def __init__(self, linux, *, adjacent=False, desktop=False, profile=None):
        self.linux = linux
        self.adjacent = adjacent
        self.objects = []
        self.programs = []
        self.ids = {}
        self.egl = False
        self.gtk_gl = False
        self.vulkan = False
        self.modules = []
        self.desktop = None
        if desktop:
            from desktop import CommandImages
            self.desktop = CommandImages(profile)

    def add(self, graph, files, *, module_start=None):
        ids = self.ids.copy()
        pending = []
        for elf in graph:
            if elf.name not in ids:
                ids[elf.name] = len(ids)
                try:
                    if self.desktop:
                        pending.append(self.desktop.prepare(elf, ids[elf.name], self.linux))
                    else:
                        pending.append(ThreadImage(elf, ids[elf.name], self.linux, annotations(elf)))
                except ValueError as error:
                    raise ValueError(f"{elf.name} ({error})") from error
        record = program_record(graph, ids, module_start=module_start)
        modules = self.modules
        if graph[0].name == "python3.14" and (self.desktop or record[-1] < record[0]):
            modules = python_sources(len(self.programs), graph, files.extension_files or cached_python())
        require(len(files.measured_modules(modules)) + len(files.scripts) +
                len(client_resources(self.programs + [record], self.objects + pending)) <= MAX_IMAGES,
                "too many extra source files")
        vulkan = graph[0].name in VULKAN_CLIENTS or linked_vulkan(graph[0])
        if self.desktop and (vulkan or needs_egl(graph)):
            check_programs(self.objects + pending, self.programs + [record])
            self.egl = True
            self.vulkan |= vulkan
        self.ids = ids
        self.modules = modules
        self.objects.extend(pending)
        self.programs.append(record)

    def write(self, files, path):
        sources = [files.paths[obj.elf.name] for obj in self.objects]
        if self.desktop:
            self.desktop.backing(self.objects, path)
        with tempfile.TemporaryDirectory(dir=path.parent) as work:
            target = Path(work) / "installed.s"
            write_bundle(target, self.linux, self.objects, self.programs, sources, files.measured_modules(self.modules),
                         adjacent=self.adjacent, scripts=files.scripts.items(), gtk_gl=self.gtk_gl)
            target.replace(path)


def main():
    parser = argparse.ArgumentParser(description="Inspect ARM64 executables on a trusted read-only Linux image")
    parser.add_argument("image", type=Path)
    parser.add_argument("programs", nargs="*")
    parser.add_argument("--reader", type=Path, default=Path("build/inspect"))
    parser.add_argument("--runner", default="")
    parser.add_argument("--linux", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--aurora-libs", action="store_true", help="Cache the pinned Aurora 262 libraries for the build")
    modes.add_argument("--discover", action="store_true", help="Resolve eligible ARM64 programs and scripts in /usr/bin")
    modes.add_argument("--list", action="store_true", help="List candidate names without preparing any code")
    modes.add_argument("--select", metavar="COUNT", type=int,
                       help="Check adaptation of up to COUNT commands including Bash and any required names")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--prepare", action="store_true")
    actions.add_argument("--desktop", action="store_true")
    parser.add_argument("--gtk-gl", action="store_true", help="Prepare GTK 4 Wayland apps for OpenGL ES")
    parser.add_argument("--installed-apps", action="store_true",
                        help="Prioritize installed desktop entries and select their display helpers")
    args = parser.parse_intermixed_args()
    if args.gtk_gl and (not args.desktop or args.select is None):
        parser.error("--gtk-gl requires --desktop and --select")
    if args.installed_apps and (not args.desktop or args.select is None):
        parser.error("--installed-apps requires --desktop and --select")
    command = [*shlex.split(args.runner), args.reader.resolve()]
    if args.aurora_libs:
        if args.programs or args.prepare or args.desktop or args.linux:
            parser.error("--aurora-libs only accepts a regular image and reader options")
        from desktop_packages import base_libraries, cache_libraries
        with root_image(args.image) as image, mounted(command, image) as files:
            libraries = base_libraries(files)
        cache_libraries(libraries)
        print("Verified libsystemd, libudev and libjpeg in build/aurora-262.")
        return
    if args.list and (args.programs or args.prepare or args.desktop):
        parser.error("--list only accepts an image and reader options")
    if args.discover and args.programs:
        parser.error("use --discover or supply program names")
    if args.select is not None:
        if not 1 <= args.select <= MAX_IMAGES:
            parser.error(f"--select accepts 1 to {MAX_IMAGES} commands")
    elif not args.programs and not args.discover and not args.list:
        args.programs = ["bash", "cat", *UTILITIES]
        if args.desktop:
            from clients import CLIENTS
            args.programs.extend(BUS_CLIENTS)
            args.programs.extend(CLIENTS)
    with root_image(args.image) as image, mounted(command, image) as files:
        if args.list:
            for name in files.inventory():
                print(name)
            return
        if args.desktop and args.select is not None:
            selection = files.select_desktop(args.select, args.programs, linux=args.linux,
                                             discover=args.installed_apps, gtk_gl=args.gtk_gl)
        elif args.select is not None:
            bundle, excluded = files.select(args.select, args.programs, args.linux)
            count = len(bundle.programs)
        else:
            graphs = files.discovered() if args.discover else files.programs(args.programs)
            count = len(graphs)
    if args.desktop and args.select is not None:
        selection.write(Path("build/ref-selected-desktop.s" if args.linux else "build/selected-desktop.s"))
        return
    files.report(count, excluded if args.select is not None else None)
    if args.prepare:
        output = Path("build/ref-installed.s" if args.linux else "build/installed.s")
        if args.select is None:
            bundle = Bundle(args.linux)
            for graph in graphs:
                bundle.add(graph, files)
        bundle.write(files, output)
    elif args.desktop:
        output = Path("build/ref-desktop-root.s" if args.linux else "build/desktop-root.s")
        generate(output, args.linux, "desktop", (files, graphs))


if __name__ == "__main__":
    main()
