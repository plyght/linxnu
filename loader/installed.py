import argparse
import contextlib
import shlex
import socket
import struct
import tempfile
from pathlib import Path

from compose import BUS_CLIENTS, ThreadImage, UTILITIES, generate, program_record, write_bundle
from elf import Elf, MAX_FILE, MAX_IMAGES, MAX_PLAN, NAME, require, resolve
from plan import annotations
from session import launch, root_handles, root_image


def receive(sock, size):
    data = bytearray(size)
    view = memoryview(data)
    while view:
        count = sock.recv_into(view)
        require(count > 0, "Linux image reader disconnected")
        view = view[count:]
    return bytes(data)


class Files:
    def __init__(self, sock):
        self.sock = sock
        self.images = {}
        self.script_data = {}
        self.scripts = {}
        self.paths = {}
        self.bytes = 0
        self.names = None

    def inventory(self):
        if self.names is None:
            self.sock.sendall(b"\x08\0/usr/bin")
            size, = struct.unpack("<q", receive(self.sock, 8))
            require(0 <= size <= 1 << 20, "invalid executable directory size")
            data = receive(self.sock, size)
            items = data.decode("ascii").split("\0")
            require(not items.pop() and len(items) <= 16384 and len(set(items)) == len(items) and
                    all(NAME.fullmatch(name) for name in items), "invalid executable directory")
            self.names = tuple(sorted(items))
        return self.names

    def discovered(self):
        names = self.inventory()
        require("bash" in names, "Arch Bash missing from the Linux image")
        return self.programs(["bash", *(name for name in names if name != "bash")])

    def read(self, path):
        require(path.parts and not path.is_absolute() and all(NAME.fullmatch(p) for p in path.parts),
                "invalid Linux image path")
        name = ("/" + path.as_posix()).encode("ascii")
        require(len(name) < 80, "Linux image path too long")
        self.sock.sendall(struct.pack("<H", len(name)) + name)
        size, = struct.unpack("<q", receive(self.sock, 8))
        if size == -2:
            return None
        require(0 < size <= MAX_FILE, "unexpected file type, mode or size")
        data = receive(self.sock, size)
        require(size >= 64 or (path.parent == Path("usr/bin") and data.startswith(b"#!")), "short ELF image")
        return data

    def __contains__(self, path):
        if path not in self.images:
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
                    image = Elf(path.name, data)
                    self.paths[path.name] = path
            self.images[path] = image
        return self.images[path] is not None

    def programs(self, names):
        require(len(set(names)) == len(names) and 0 < len(names) <= MAX_IMAGES,
                "empty or duplicate program list")
        require(all(NAME.fullmatch(name) for name in names), "expected program basenames")
        graphs = []
        scripts = {}
        for name in names:
            path = Path("usr/bin", name)
            if path not in self:
                require(graphs and path in self.script_data, "missing installed executable " + name)
                data = self.script_data[path]
                if data.split(b"\n", 1)[0][2:].lstrip().startswith(b"/usr/bin/env"):
                    require("env" in names, "include env with installed env scripts")
                scripts[path] = data
                continue
            graph = resolve(path, self, self.images.__getitem__)
            if not graphs:
                require(self.read(Path("bin/sh")) == graph[0].data, "first program must match /bin/sh")
                interp = Path(graph[0].interp[1:])
                if self.paths[graph[1].name] != interp:
                    require(self.read(interp) == graph[1].data, "interpreter paths disagree")
            else:
                require(graph[1] is graphs[0][1] and graph[0].interp == graphs[0][0].interp,
                        "incompatible installed interpreters")
            graphs.append(graph)
        self.scripts = scripts
        return graphs


@contextlib.contextmanager
def mounted(command, image, selection=None, *, attached_fd=None, direct=False):
    handles = root_handles(image, selection, attached_fd=attached_fd, direct=direct)
    with reader(command, handles, b" direct partition reads" if direct else None) as files:
        yield files


@contextlib.contextmanager
def reader(command, handles, evidence=None, *, report=None):
    client, server = socket.socketpair()
    with client, server, tempfile.TemporaryFile() as errors, handles as (fds, env), launch(
            command, stdin=server, stdout=server, stderr=errors, pass_fds=fds, env=env) as process:
        server.close()
        client.settimeout(45)
        try:
            yield Files(client)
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


def prepare(files, graphs, path, linux):
    objects, programs, sources = [], [], []
    ids = {}
    with tempfile.TemporaryDirectory(dir=path.parent) as work:
        for graph in graphs:
            for elf in graph:
                if elf.name not in ids:
                    ids[elf.name] = len(objects)
                    positions = annotations(elf)
                    objects.append(ThreadImage(elf, len(objects), linux, positions))
                    sources.append(files.paths[elf.name])
            programs.append(program_record(graph, ids))
        target = Path(work) / "installed.s"
        write_bundle(target, linux, objects, programs, sources, scripts=files.scripts.items())
        target.replace(path)


def main():
    parser = argparse.ArgumentParser(description="Inspect ARM64 executables on a trusted read-only Linux image")
    parser.add_argument("image", type=Path)
    parser.add_argument("programs", nargs="*")
    parser.add_argument("--reader", type=Path, default=Path("build/inspect"))
    parser.add_argument("--runner", default="")
    parser.add_argument("--linux", action="store_true")
    parser.add_argument("--discover", action="store_true", help="Resolve eligible ARM64 programs and shell scripts in /usr/bin")
    parser.add_argument("--list", action="store_true", help="List candidate names without preparing any code")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--prepare", action="store_true")
    actions.add_argument("--desktop", action="store_true")
    args = parser.parse_args()
    if args.list and (args.programs or args.prepare or args.desktop or args.discover):
        parser.error("--list only accepts an image and reader options")
    if args.discover and args.programs:
        parser.error("use --discover or supply program names")
    if not args.programs and not args.discover and not args.list:
        args.programs = ["bash", "cat", *UTILITIES]
        if args.desktop:
            from clients import CLIENTS
            args.programs.extend(BUS_CLIENTS)
            args.programs.extend(CLIENTS)
    command = [*shlex.split(args.runner), args.reader.resolve()]
    with root_image(args.image) as image, mounted(command, image) as files:
        if args.list:
            for name in files.inventory():
                print(name)
            return
        graphs = files.discovered() if args.discover else files.programs(args.programs)
    scripts = "1 script" if len(files.scripts) == 1 else f"{len(files.scripts)} scripts"
    print(f"Resolved {len(graphs)} commands, {scripts}, {len(files.paths)} distinct ELF objects and {files.bytes} bytes")
    if args.prepare:
        output = Path("build/ref-installed.s" if args.linux else "build/installed.s")
        prepare(files, graphs, output, args.linux)
    elif args.desktop:
        output = Path("build/ref-desktop-root.s" if args.linux else "build/desktop-root.s")
        generate(output, args.linux, "desktop", (files, graphs))


if __name__ == "__main__":
    main()
