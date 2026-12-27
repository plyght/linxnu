import concurrent.futures
import contextlib
import json
import select
import socket
import subprocess
import time

from session import client_env, filesystem_request, start_shell

FOOT_ENV = b"LANG=C LC_CTYPE=C.UTF-8 HISTFILE=/dev/null "
FOOT_OPTIONS = (b" --config=/dev/null --override=workers=0 --override=tweak.max-shm-pool-size-mb=0 "
                b"--term=xterm-256color '--font=DejaVu Sans Mono:size=9' --log-no-syslog ")
INTERACTIVE = b"/usr/bin/bash --noprofile --norc -i"
FOOT = FOOT_ENV + b"foot" + FOOT_OPTIONS + INTERACTIVE
TERMINAL = FOOT_ENV + b"exec /usr/bin/foot" + FOOT_OPTIONS
EDITORS = {"mg": b"/usr/bin/mg -n", "nano": b"/usr/bin/nano -I"}
COMMANDS = {
    "foot": TERMINAL + INTERACTIVE,
    **{name: TERMINAL + editor + b" /tmp/note" for name, editor in EDITORS.items()},
    "nnn": TERMINAL + b"/usr/bin/nnn -Aco",
    "weston-simple-shm": b"exec /usr/bin/weston-simple-shm",
    "weston-simple-egl": b"exec /usr/bin/weston-simple-egl",
    "vkcube": b"exec /usr/bin/vkcube --wsi wayland",
}


def can_open(name, names):
    if name == "nnn":
        return "foot" in names and any(editor in names for editor in EDITORS)
    return name not in EDITORS or "foot" in names


def supported(files, verified=None):
    if verified is not None:
        files = set(files) & {"/usr/bin/" + command for command, matches in verified.items() if matches}
    names = tuple(name for name in COMMANDS if "/usr/bin/" + name in files)
    return tuple(name for name in names if can_open(name, names))


def available(command, verified=None):
    linked = subprocess.check_output([*command, "--list-commands"], stdin=subprocess.DEVNULL,
                                     env=client_env(), text=True, timeout=20)
    return supported(set(linked.splitlines()), verified)


def menu_commands(names, *, writable=False):
    if len(set(names)) != len(names) or any(name not in COMMANDS for name in names):
        raise ValueError("Invalid application list")
    entries = {name: COMMANDS[name] for name in names}
    if any(not can_open(name, entries) for name in names):
        raise ValueError("Missing terminal or editor")
    editors = {name: command for name, command in EDITORS.items() if name in entries}
    if "nnn" in entries:
        editor = next(iter(editors.values()))
        entries["nnn"] = (b"XDG_CONFIG_HOME=$XDG_RUNTIME_DIR EDITOR='%s' NNN_OPENER='%s' " % (editor, editor)
                          + entries["nnn"])
    if writable:
        for name, command in editors.items():
            entries[name] = b"umask 077; " + TERMINAL + command + b' "$HOME/linxnu-note"'
    return entries


def fork_connection(source):
    client, service = socket.socketpair()
    try:
        with service:
            status, _ = filesystem_request(source, 220, peer=service)
            if status:
                raise RuntimeError(f"Filesystem refused another application ({status})")
        return client
    except BaseException:
        client.close()
        raise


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
    def __init__(self, line, command, root, cwd, errors, bus, session):
        self.stack = contextlib.ExitStack()
        try:
            self.stream, remote = socket.socketpair()
            self.stack.enter_context(self.stream)
            with remote, fork_connection(root) as channel:
                self.process = self.stack.enter_context(
                    start_shell(command, channel.fileno(), remote, cwd, errors, bus, session, False))
            self.stream.sendall(line + b"\n")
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


def serve(control, entries, command, root, cwd, errors, bus, session):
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
                buffer, pending = requests(buffer, data, entries)
                for name in pending:
                    if len(apps) < 8:
                        apps.append(Application(entries[name], command, root, cwd, errors, bus, session))
    finally:
        close_windows(session, apps)


@contextlib.contextmanager
def menu(names, command, root, cwd, errors, bus, session, *, writable=False):
    if not names:
        yield None
        return
    entries = menu_commands(names, writable=writable)
    parent, panel = socket.socketpair()
    with parent, panel, fork_connection(root.shell) as channel, concurrent.futures.ThreadPoolExecutor(1) as pool:
        parent.sendall(json.dumps(names, separators=(",", ":")).encode("ascii") + b"\n")
        worker = pool.submit(serve, parent, entries, command, channel, cwd, errors, bus, session)
        try:
            yield panel
        finally:
            panel.close()
            with contextlib.suppress(OSError):
                parent.shutdown(socket.SHUT_RD)
            worker.result(timeout=45)
