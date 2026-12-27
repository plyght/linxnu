import contextlib
import fcntl
import json
import os
import re
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
from typing import NamedTuple
from uuid import UUID


def endpoints(channel, tag, count):
    data, fds, flags, _ = socket.recv_fds(channel, 1, count + 1)
    if data != tag or len(fds) != count or flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC):
        for fd in fds:
            os.close(fd)
        raise ValueError(f"Missing private {tag!r} connection")
    result = []
    try:
        for fd in fds:
            item = socket.socket(fileno=fd)
            result.append(item)
            item.set_inheritable(False)
        if tag in (b"I", b"W"):
            channel.sendall(b"R")
    except BaseException:
        for item in result:
            item.close()
        for fd in fds[len(result):]:
            os.close(fd)
        raise
    return result


@contextlib.contextmanager
def launch(command, **options):
    with subprocess.Popen(command, **options) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                if options.get("start_new_session"):
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    except PermissionError:
                        if process.poll() is None:
                            process.kill()
                else:
                    process.kill()
                process.wait()


@contextlib.contextmanager
def root_image(path):
    before = os.lstat(path)
    if not stat.S_ISREG(before.st_mode) or before.st_size < 1 << 20:
        raise ValueError("Expected a regular Linux image")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as image:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = os.fstat(fd)
        if not os.path.samestat(before, current) or not stat.S_ISREG(current.st_mode):
            raise ValueError("Linux image changed while opening")
        yield image
        after = os.fstat(fd)
        if (not os.path.samestat(after, os.lstat(path)) or current.st_size != after.st_size or
                current.st_mtime_ns != after.st_mtime_ns):
            raise ValueError("Linux image changed during session")


def root_env(image, selection_fd=None):
    env = dict(client_env(), LINXNU_SAMPLE_FD=str(image.fileno()))
    if selection_fd is not None:
        env["LINXNU_SAMPLE_GPT"] = f"selection-v1:{selection_fd}"
    return env


def selection_bytes(selection):
    if not isinstance(selection, tuple) or len(selection) != 8:
        raise ValueError("Invalid Linux image selection")
    uid, parent, child, size, sector, start, length, kind = selection
    if (not isinstance(uid, UUID) or not uid.int or not isinstance(parent, str) or
            not re.fullmatch(r"disk(?:0|[1-9][0-9]*)", parent) or not isinstance(child, str) or
            not re.fullmatch(parent + r"s[1-9][0-9]*", child) or kind not in ("data", "ARM64 root") or
            not all(type(v) is int and 0 < v < 1 << 63 for v in (size, sector, start, length)) or
            sector not in (512, 4096) or
            size % sector or start % sector or length % 4096 or not 128 << 20 <= length <= 2 << 40 or
            start < 2 * sector + 16384 or start + length > size - sector - 16384):
        raise ValueError("Invalid Linux image selection")
    return struct.pack("<16sQQQII", uid.bytes_le, size, start, length, sector, 1 if kind == "data" else 2)


def selection_record(image, selection, *, direct=False):
    record = selection_bytes(selection)
    uid, parent, child, size, sector, start, length, kind = selection
    info = os.fstat(image.fileno())
    if direct:
        if (not stat.S_ISBLK(info.st_mode) or image.fileno() < 3 or
                fcntl.fcntl(image.fileno(), fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY or
                uid.version != 4 or parent == "disk0" or child != parent + "s2" or kind != "data" or
                sector != 512 or start != 2 << 20 or length not in (256 << 20, 512 << 20) or
                size != length + (3 << 20)):
            raise ValueError("Invalid test image parent")
    elif size != info.st_size:
        raise ValueError("Invalid Linux image selection")
    return record


def client_env():
    env = os.environ.copy()
    for key in ("LINXNU_SAMPLE_FD", "LINXNU_SAMPLE_GPT", "LINXNU_DURABILITY",
                "LINXNU_MEDIA_FD", "LINXNU_MEDIA_SELECTION", "LINXNU_MEDIA_ACCESS"):
        env.pop(key, None)
    return env


class SharedRoot(NamedTuple):
    compositor: socket.socket
    panel: socket.socket
    shell: socket.socket


def filesystem_request(source, number, arg=0, second=0, third=0, *, peer=None, limit=0, body=b""):
    if len(body) > 32768 or not 0 <= limit <= 32768 or (peer is not None and body):
        raise ValueError("Invalid filesystem request")
    timeout = source.gettimeout()
    try:
        source.settimeout(30)
        packet = struct.pack("<QqQQQQQ", number, arg, second, third, 0, 0, len(body)) + body
        count = 0
        if peer is not None:
            count = socket.send_fds(source, [packet], [peer.fileno()])
            if not count:
                raise OSError("Failed to send the filesystem connection")
        source.sendall(packet[count:])

        def read(size):
            reply = bytearray()
            while len(reply) < size:
                data = source.recv(size - len(reply))
                if not data:
                    raise OSError("Filesystem service stopped during launch")
                reply.extend(data)
            return bytes(reply)

        status, size = struct.unpack("<qQ", read(16))
        if size > limit:
            raise ValueError("Invalid filesystem reply")
        return status, read(size)
    finally:
        source.settimeout(timeout)


def session_owner(root, user):
    if user is None:
        return None
    uid, effective, gid, group = (filesystem_request(root.shell, nr)[0] for nr in range(174, 178))
    if uid != effective or gid != group or not 1000 <= uid <= 60000 or not 1 <= gid <= 60000:
        raise ValueError("The Linux account could not be selected")
    status, name = filesystem_request(root.shell, 0x10001, uid, limit=33)
    if status or name != user.encode("ascii") + b"\0":
        raise ValueError("The Linux account changed")
    return uid, gid


@contextlib.contextmanager
def selection_channel(payload):
    reader, writer = os.pipe()
    try:
        with os.fdopen(writer, "wb", buffering=0) as pipe:
            os.set_blocking(reader, False)
            if pipe.write(payload) != len(payload):
                raise OSError("Short Linux volume selection")
        yield reader
    finally:
        os.close(reader)


def media_descriptor(fd, writable):
    if type(fd) is not int or fd < 3 or not stat.S_ISBLK(os.fstat(fd).st_mode):
        return False
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    if writable:
        return flags & (os.O_ACCMODE | os.O_APPEND | os.O_SYNC) == os.O_RDWR | os.O_SYNC
    return flags & (os.O_ACCMODE | os.O_APPEND) == os.O_RDONLY


@contextlib.contextmanager
def media_handles(fd, selection, *, writable=False):
    if not media_descriptor(fd, writable):
        raise ValueError("Unexpected partition access mode")
    with selection_channel(selection_bytes(selection)) as reader:
        env = dict(client_env(), LINXNU_MEDIA_FD=str(fd), LINXNU_MEDIA_SELECTION=str(reader))
        if writable:
            env["LINXNU_MEDIA_ACCESS"] = "read-write"
        yield [fd, reader], env


@contextlib.contextmanager
def root_handles(image, selection=None, *, attached_fd=None, direct=False):
    if direct and (selection is None or attached_fd is None or attached_fd == image.fileno()):
        raise ValueError("Missing test partition")
    with contextlib.ExitStack() as services:
        fds = [image.fileno()]
        selection_fd = None
        if selection is not None:
            payload = selection_record(image, selection, direct=direct)
            selection_fd = services.enter_context(selection_channel(payload))
            fds.append(selection_fd)
        env = root_env(image, selection_fd)
        if attached_fd is not None:
            if (selection_fd is None or type(attached_fd) is not int or attached_fd < 3 or
                    not stat.S_ISBLK(os.fstat(attached_fd).st_mode) or
                    fcntl.fcntl(attached_fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY):
                raise ValueError("Invalid read-only test partition")
            mode = "direct-v1" if direct else "attached-v1"
            env["LINXNU_SAMPLE_GPT"] = f"{mode}:{attached_fd}:{selection_fd}"
            fds.append(attached_fd)
        yield fds, env


def shared_root(command, image, cwd, errors, selection=None, *, attached_fd=None, direct=False, user=None):
    if user is not None and (selection is not None or attached_fd is not None or direct):
        raise ValueError("The account option requires a regular Linux image")
    handles = root_handles(image, selection, attached_fd=attached_fd, direct=direct)
    return root_service(command, handles, cwd, errors, user=user)


def account_source(handles, env, *, writable=False):
    if len(handles) == 1:
        return (env.get("LINXNU_SAMPLE_FD") == str(handles[0]) and
                {"LINXNU_SAMPLE_GPT", "LINXNU_MEDIA_FD", "LINXNU_MEDIA_SELECTION", "LINXNU_MEDIA_ACCESS"}.isdisjoint(env) and
                stat.S_ISREG(os.fstat(handles[0]).st_mode))
    if len(handles) != 2 or sys.platform != "darwin":
        return False
    device, selection = handles
    return (device >= 3 and selection >= 3 and device != selection and
            {"LINXNU_SAMPLE_FD", "LINXNU_SAMPLE_GPT", "LINXNU_DURABILITY"}.isdisjoint(env) and
            env.get("LINXNU_MEDIA_FD") == str(device) and env.get("LINXNU_MEDIA_SELECTION") == str(selection) and
            env.get("LINXNU_MEDIA_ACCESS") == ("read-write" if writable else None) and
            media_descriptor(device, writable) and stat.S_ISFIFO(os.fstat(selection).st_mode) and
            fcntl.fcntl(selection, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY)


def root_channels(clients, services):
    channels, fds = [], []
    for _ in SharedRoot._fields:
        client, service = socket.socketpair()
        channels.append(clients.enter_context(client))
        fds.append(services.enter_context(service).fileno())
    return SharedRoot(*channels), fds


@contextlib.contextmanager
def root_service(command, source, cwd, errors, *, user=None, preflight=None, on_mounted=None):
    with contextlib.ExitStack() as clients, contextlib.ExitStack() as services, contextlib.ExitStack() as checks:
        root, fds = root_channels(clients, services)
        args = list(command)
        if preflight is not None:
            if not user or not callable(preflight):
                raise ValueError("A writable mount requires an account and desktop check")
            probe, probe_fds = root_channels(checks, services)
            control, remote = socket.socketpair()
            clients.enter_context(control)
            probe_fds.append(services.enter_context(remote).fileno())
            args.extend(("--mount-session", *map(str, probe_fds)))
        args.extend(("--root-service", *map(str, fds)))
        if preflight is not None:
            fds.extend(probe_fds)
        handles, env = services.enter_context(source)
        if user is not None:
            if (not isinstance(user, str) or user == "root" or not re.fullmatch("[a-z_][a-z_0-9-]{0,31}", user) or
                    not account_source(handles, env, writable=preflight is not None)):
                raise ValueError("Expected a matching Linux filesystem and non-root account")
            args.extend(("--user", user))
        elif "LINXNU_MEDIA_ACCESS" in env:
            raise ValueError("Missing Linux account")
        start = launch if preflight is None else subprocess.Popen
        with start(args, cwd=cwd, pass_fds=[*handles, *fds], env=env, start_new_session=preflight is not None,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors) as process:
            try:
                services.close()
                if preflight is not None:
                    identity = session_owner(probe, user)
                    preflight(probe)
                    checks.close()
                    control.sendall(b"W")
                    if session_owner(root, user) != identity:
                        raise ValueError("The Linux account changed while mounting")
                    if on_mounted is not None:
                        on_mounted(process)
                yield root
            finally:
                checks.close()
                clients.close()
                if process.wait(timeout=30 if preflight is None else None) and (
                        preflight is None or sys.exc_info()[0] is None):
                    if user is not None:
                        raise ValueError(f"Linux filesystem failed for the requested account ({process.returncode})")
                    raise RuntimeError(f"Linux filesystem exited with status {process.returncode}")


def start_shell(command, fd, server, cwd, errors, bus, compositor, terminal):
    args = [*command, "--command-pty" if terminal else "--command-fd", str(fd)]
    options = dict(cwd=cwd, env=client_env(), pass_fds=[fd], stdin=server, stdout=server, stderr=errors,
                   start_new_session=True)
    if bus is not None:
        return bus.commands(args, desktop=compositor, **options)
    if compositor is not None:
        raise ValueError("Compositor commands require a private session")
    return launch(args, **options)


@contextlib.contextmanager
def command_stream(command, root, cwd, errors, *, bus=None, compositor=None):
    client, server = socket.socketpair()
    fd = root.shell.fileno()
    with client, server, start_shell(command, fd, server, cwd, errors, bus, compositor, False) as shell:
        root.shell.close()
        server.close()
        yield client, shell
        client.close()
        code = shell.wait(timeout=20)
        if code < 0 or code == 125:
            raise RuntimeError(f"Linux command process exited with status {code}")


def finish_terminal(terminal, shell):
    if terminal.closed or shell.poll() is not None:
        return
    fd = terminal.fileno()
    try:
        group = os.tcgetpgrp(fd)
        if group <= 0 or group == shell.pid or os.getsid(group) != shell.pid:
            return
        settings = termios.tcgetattr(fd)
        if not settings[3] & termios.ISIG or settings[6][termios.VINTR] != b"\x03":
            return
        os.set_blocking(fd, False)
        os.write(fd, b"\x03")
        end = time.monotonic() + 2
        while shell.poll() is None and os.tcgetpgrp(fd) == group and time.monotonic() < end:
            time.sleep(0.01)
    except (OSError, termios.error):
        pass


@contextlib.contextmanager
def command_terminal(command, root, cwd, errors, *, bus=None, compositor=None):
    client, server = socket.socketpair()
    fd = root.shell.fileno()
    with client, server, start_shell(command, fd, server, cwd, errors, bus, compositor, True) as shell:
        root.shell.close()
        server.close()
        client.settimeout(30)
        tag, files, flags, _ = socket.recv_fds(client, 1, 2)
        if (tag != b"T" or len(files) != 1 or flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC) or
                files[0] < 3 or not os.isatty(files[0])):
            for item in files:
                os.close(item)
            raise ValueError("Missing private Linux terminal")
        with os.fdopen(files[0], "r+b", buffering=0) as terminal:
            os.set_inheritable(terminal.fileno(), False)
            client.close()
            try:
                yield terminal, shell
            finally:
                finish_terminal(terminal, shell)
        code = shell.wait(timeout=20)
        if (code < 0 and code != -signal.SIGHUP) or code == 125:
            raise RuntimeError(f"Linux interactive shell exited with status {code}")


class Desktop:
    def __init__(self, channel, cwd, errors, image=None, root=None):
        self.channel = channel
        self.cwd = cwd
        self.errors = errors
        self.image = image
        self.root = root
        self.lock = threading.Lock()
        self.channel.settimeout(45)
        self.ipc, self.seat = endpoints(channel, b"I", 2)
        self.seat.settimeout(5)

    def close(self):
        self.ipc.close()
        self.seat.close()

    def connection(self):
        with self.lock:
            self.channel.sendall(b"I")
            ipc, seat = endpoints(self.channel, b"I", 2)
        seat.close()
        return ipc

    def wayland(self):
        with self.lock:
            self.channel.sendall(b"W")
            return endpoints(self.channel, b"W", 2)

    def request(self, message):
        with self.connection() as ipc:
            ipc.settimeout(30)
            ipc.sendall(json.dumps(message).encode() + b"\n")
            with ipc.makefile("rb") as stream:
                data = stream.readline(65537)
            if len(data) > 65536 or not data.endswith(b"\n"):
                raise ValueError("Invalid Niri response")
            reply = json.loads(data)
            if list(reply) != ["Ok"]:
                raise ValueError(f"Niri rejected {message!r}")
            return reply["Ok"]

    @contextlib.contextmanager
    def application(self, command, shell=False, channels=None, *, bus=None):
        if bus is not None and not shell:
            raise ValueError("Expected a Quickshell session bus client")
        if channels and (not shell or set(channels) - {"niri", "shell", "terminal", "apps", "preferences", "files"} or
                         {"shell", "terminal"} <= set(channels)):
            raise ValueError("Expected private Quickshell channels")
        if channels and {"preferences", "files"}.intersection(channels) and (
                self.root is None or "--pond-sidebar" not in command or "niri" not in channels):
            raise ValueError("Pond home access requires a mounted sidebar")
        display, allocator = self.wayland()
        with display, allocator, contextlib.ExitStack() as stack:
            allocator.setblocking(True)
            args = list(command)
            extra = ()
            env = None
            if shell:
                parent, child = socket.socketpair()
                stack.enter_context(parent)
                stack.enter_context(child)
                parent.settimeout(45)
                extra = (child.fileno(),)
                args.extend(["--ipc-fd", str(child.fileno())])
                if channels and "niri" in channels:
                    channels = dict(channels, actions=stack.enter_context(self.connection()))
                for name, stream in (channels or {}).items():
                    if stream.fileno() < 3 or stream.fileno() in extra:
                        raise ValueError("Invalid or repeated Quickshell stream")
                    extra += (stream.fileno(),)
                    args.extend([f"--{name}-fd", str(stream.fileno())])
                if self.root is not None:
                    extra += (self.root.panel.fileno(),)
                    args.extend(["--root-fd", str(self.root.panel.fileno())])
                    env = client_env()
                elif self.image is not None:
                    extra += (self.image.fileno(),)
                    env = root_env(self.image)
                args.append("--no-color")
            options = dict(pass_fds=extra, cwd=self.cwd, env=env, stdin=display,
                           stdout=allocator, stderr=self.errors)
            task = (bus.client(command, args[len(command):], **options) if bus is not None
                    else launch(args, **options))
            process = stack.enter_context(task)
            display.close()
            allocator.close()
            if shell:
                if self.root is not None:
                    self.root.panel.close()
                child.close()
                ipc, = endpoints(parent, b"Q", 1)
                stack.enter_context(ipc)
                parent.close()
                if channels and "actions" in channels:
                    channels["actions"].close()
            yield process
            if shell and process.poll() is None:
                ipc.sendall(b"\x01")
            if process.wait(timeout=45 if shell else 15):
                raise RuntimeError(f"{command[-1]} failed with status {process.returncode}")


@contextlib.contextmanager
def desktop(command, cwd, config, output, errors, image=None, notify=None, root=None, export=None, drop=None,
            *, layout=None):
    if sum(option is not None for option in (config, image, root)) != 1:
        raise ValueError("Expected one Niri configuration source")
    filename = "config.kdl"
    if layout is not None:
        if root is None or not isinstance(layout, bytes) or not 0 < len(layout) <= 16384 or b"\0" in layout:
            raise ValueError("Invalid Pond session settings")
        status, _ = filesystem_request(root.compositor, 0x10004, body=layout)
        if status:
            raise ValueError("Could not install the private Pond session settings")
        filename = "/run/linxnu-niri.kdl"
    host, guest = socket.socketpair()
    with host, guest, contextlib.ExitStack() as stack:
        args = list(command)
        fds = [guest.fileno()]
        for option, channel in (("--export-fd", export), ("--drop-fd", drop)):
            if channel is not None:
                args.extend([option, str(channel.fileno())])
                fds.append(channel.fileno())
        if notify is not None:
            args.extend(["--close-fd", str(notify.fileno())])
            fds.append(notify.fileno())
        args.extend(["--session-fd", str(guest.fileno())])
        env = None
        if root is not None:
            source = subprocess.DEVNULL
            fds.append(root.compositor.fileno())
            args.extend(["--root-fd", str(root.compositor.fileno())])
            env = client_env()
        elif image is None:
            source = stack.enter_context(tempfile.TemporaryFile())
            source.write(config)
            source.seek(0)
            args.extend(["--ram-file", "config.kdl", "--"])
        else:
            source = subprocess.DEVNULL
            fds.append(image.fileno())
            env = root_env(image)
        args.extend(["--config", filename])
        with launch(args, pass_fds=fds, cwd=cwd, env=env, stdin=source, stdout=output, stderr=errors) as niri:
            guest.close()
            if root is not None:
                root.compositor.close()
            with contextlib.closing(Desktop(host, cwd, errors, image, root)) as session:
                yield session, niri
            if niri.poll() is None:
                host.sendall(b"Q")
            if niri.wait(timeout=30):
                raise RuntimeError(f"Niri exited with status {niri.returncode}")
