import concurrent.futures
import contextlib
import json
import select
import socket
import struct
import subprocess
import time

from session import client_env, start_shell

FOOT_ENV = b"LANG=C LC_CTYPE=C.UTF-8 HISTFILE=/dev/null "
FOOT_OPTIONS = (b" --config=/dev/null --override=workers=0 --override=tweak.max-shm-pool-size-mb=0 "
                b"--term=xterm-256color '--font=DejaVu Sans Mono:size=9' --log-no-syslog ")
INTERACTIVE = b"/usr/bin/bash --noprofile --norc -i"
FOOT = FOOT_ENV + b"foot" + FOOT_OPTIONS + INTERACTIVE
TERMINAL = FOOT_ENV + b"exec /usr/bin/foot" + FOOT_OPTIONS
COMMANDS = {
    "foot": TERMINAL + INTERACTIVE,
    "mg": TERMINAL + b"/usr/bin/mg -n /tmp/note",
    "weston-simple-shm": b"exec /usr/bin/weston-simple-shm",
    "weston-simple-egl": b"exec /usr/bin/weston-simple-egl",
}


def available(command):
    linked = subprocess.check_output([*command, "--list-commands"], stdin=subprocess.DEVNULL,
                                     env=client_env(), text=True, timeout=20)
    files = set(linked.splitlines())
    return tuple(name for name in COMMANDS if "/usr/bin/" + name in files and
                 (name != "mg" or "/usr/bin/foot" in files))


def fork_connection(source):
    client, service = socket.socketpair()
    timeout = source.gettimeout()
    try:
        with service:
            source.settimeout(30)
            packet = struct.pack("<7Q", 220, 0, 0, 0, 0, 0, 0)
            count = socket.send_fds(source, [packet], [service.fileno()])
            if not count:
                raise OSError("Failed to send the filesystem connection")
            source.sendall(packet[count:])
            reply = bytearray()
            while len(reply) < 16:
                data = source.recv(16 - len(reply))
                if not data:
                    raise OSError("Filesystem service stopped during launch")
                reply.extend(data)
            status, size = struct.unpack("<qQ", reply)
            if status or size:
                raise RuntimeError(f"Filesystem refused another application ({status})")
        return client
    except BaseException:
        client.close()
        raise
    finally:
        source.settimeout(timeout)


def requests(buffer, data, names):
    lines = (buffer + data).split(b"\n")
    buffer = lines.pop()
    if len(buffer) > 63:
        raise ValueError("Oversized application request")
    result = []
    for line in lines:
        name = line.decode("ascii")
        if name not in names or name not in COMMANDS:
            raise ValueError("Unexpected application request")
        result.append(name)
    return buffer, result


class Application:
    def __init__(self, name, command, root, cwd, errors, bus, session):
        self.name = name
        self.stack = contextlib.ExitStack()
        try:
            self.stream, remote = socket.socketpair()
            self.stack.enter_context(self.stream)
            with remote, fork_connection(root) as channel:
                self.process = self.stack.enter_context(
                    start_shell(command, channel.fileno(), remote, cwd, errors, bus, session, False))
            self.stream.sendall(COMMANDS[name] + b"\n")
            self.stream.shutdown(socket.SHUT_WR)
        except BaseException:
            self.stack.close()
            raise

    def service(self, ready):
        if self.stream in ready:
            try:
                if not self.stream.recv(16384):
                    self.stream.close()
            except ConnectionResetError:
                self.stream.close()
        if self.process.poll() is None:
            return True
        self.stack.close()
        return False


def close_windows(session, apps):
    if not apps:
        return
    try:
        pids = {app.process.pid for app in apps if app.process.poll() is None}
        for window in session.request("Windows")["Windows"]:
            if window.get("pid") in pids:
                session.request({"Action": {"CloseWindow": {"id": window["id"]}}})
        deadline = time.monotonic() + 3
        for app in apps:
            with contextlib.suppress(subprocess.TimeoutExpired):
                app.process.wait(timeout=max(0, deadline - time.monotonic()))
    finally:
        with contextlib.ExitStack() as stack:
            for app in apps:
                stack.callback(app.stack.close)


def serve(control, names, command, root, cwd, errors, bus, session):
    buffer = b""
    apps = []
    try:
        while True:
            sockets = [control, *(app.stream for app in apps if app.stream.fileno() >= 0)]
            ready = select.select(sockets, [], [], 0.25 if apps else None)[0]
            apps = [app for app in apps if app.service(ready)]
            if control in ready:
                data = control.recv(512)
                if not data:
                    return
                buffer, pending = requests(buffer, data, names)
                for name in pending:
                    if len(apps) < 8:
                        apps.append(Application(name, command, root, cwd, errors, bus, session))
    finally:
        close_windows(session, apps)


@contextlib.contextmanager
def menu(names, command, root, cwd, errors, bus, session):
    if not names:
        yield None
        return
    if len(set(names)) != len(names) or any(name not in COMMANDS for name in names):
        raise ValueError("Invalid application list")
    parent, panel = socket.socketpair()
    with parent, panel, fork_connection(root.shell) as channel, concurrent.futures.ThreadPoolExecutor(1) as pool:
        parent.sendall(json.dumps(names, separators=(",", ":")).encode("ascii") + b"\n")
        worker = pool.submit(serve, parent, names, command, channel, cwd, errors, bus, session)
        try:
            yield panel
        finally:
            panel.close()
            with contextlib.suppress(OSError):
                parent.shutdown(socket.SHUT_RD)
            worker.result(timeout=45)
