import concurrent.futures
import configparser
import contextlib
import json
import re
import select
import socket
import stat
import struct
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
MAX_DESKTOP = 16384
MAX_APPS = 32
APP_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,62}")
COMMANDS = {
    "foot": TERMINAL + INTERACTIVE,
    **{name: TERMINAL + editor + b" /tmp/note" for name, editor in EDITORS.items()},
    "nnn": TERMINAL + b"/usr/bin/nnn -Aco",
    "weston-simple-shm": b"exec /usr/bin/weston-simple-shm",
    "weston-simple-egl": b"exec /usr/bin/weston-simple-egl",
    "vkcube": b"exec /usr/bin/vkcube --wsi wayland",
    "weston-simple-vulkan": b"exec /usr/bin/weston-simple-vulkan",
}


def can_open(name, names):
    if name == "nnn":
        return "foot" in names and any(editor in names for editor in EDITORS)
    return name not in EDITORS or "foot" in names


def extra_commands(extra):
    if len(extra) > MAX_APPS:
        raise ValueError("Pond supports at most 32 menu entries.")
    entries = {}
    for name, terminal in extra:
        if name == "bash":
            raise ValueError("Use --foot or --terminal for Bash.")
        if not APP_NAME.fullmatch(name) or name in entries or name in COMMANDS:
            raise ValueError("Use unique program basenames outside the built-in Apps list.")
        entries[name] = (TERMINAL if terminal else b"exec ") + b"/usr/bin/" + name.encode("ascii")
    return entries


def supported(files, verified=None, *, extra=()):
    if verified is not None:
        files = set(files) & {"/usr/bin/" + command for command, matches in verified.items() if matches}
    names = tuple(name for name in COMMANDS if "/usr/bin/" + name in files)
    names = tuple(name for name in names if can_open(name, names))
    if extra:
        if verified is None:
            raise ValueError("Additional apps need a verified installation.")
        added = extra_commands(extra)
        if any(terminal for _, terminal in extra) and "foot" not in names:
            raise ValueError("--terminal-app requires Foot. Prepare it with --setup --require foot.")
        for name in added:
            if "/usr/bin/" + name not in files:
                raise ValueError(f"Could not verify {name}. Prepare the executable with --setup --require {name}.")
        names += tuple(added)
        if len(names) > MAX_APPS:
            raise ValueError("Pond supports at most 32 menu entries including built-in apps.")
    return names


def linked_files(command):
    linked = subprocess.check_output([*command, "--list-commands"], stdin=subprocess.DEVNULL,
                                     env=client_env(), text=True, timeout=20)
    return set(linked.splitlines())


def available(command, verified=None, *, extra=()):
    return supported(linked_files(command), verified, extra=extra)


def menu_commands(names, *, writable=False, extra=()):
    choices = COMMANDS | extra_commands(extra)
    if (len(names) > MAX_APPS or len(set(names)) != len(names) or any(name not in choices for name in names) or
            any(name not in names or terminal and "foot" not in names for name, terminal in extra)):
        raise ValueError("Invalid application list")
    entries = {name: choices[name] for name in names}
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


def desktop_fields(data):
    if not 0 < len(data) <= MAX_DESKTOP or re.search(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", data):
        return None
    desktop = configparser.RawConfigParser(delimiters=("=",), comment_prefixes=("#",))
    desktop.optionxform = str
    try:
        desktop.read_string("\n".join(line.strip() for line in data.decode("utf-8").split("\n")))
    except (UnicodeError, configparser.Error):
        return None
    if desktop.defaults() or desktop.sections()[:1] != ["Desktop Entry"]:
        return None
    fields = desktop["Desktop Entry"]
    if (fields.get("Type") != "Application" or not fields.get("Name") or
            any(fields.get(key, "false") != "false" for key in ("Hidden", "NoDisplay"))):
        return None
    return fields


def desktop_terms(data):
    fields = desktop_fields(data)
    if fields is None:
        return None
    terms = {}
    for key in ("Name", "GenericName", "Keywords", "Comment"):
        text = fields.get(key, "")
        if "/" not in text and "\\" not in text:
            terms.update(dict.fromkeys(re.findall(r"[a-z0-9]+", text.lower())))
    return " ".join(terms)[:320].rstrip()


def desktop_launch(name, data):
    fields = desktop_fields(data)
    if (fields is None or not APP_NAME.fullmatch(name) or fields.get("DBusActivatable", "false") != "false"
            or any(key in fields for key in ("OnlyShowIn", "NotShowIn", "Path"))):
        return None
    executable = (name, "/usr/bin/" + name)
    parts = fields.get("Exec", "").split()
    terminal = fields.get("Terminal", "false")
    if (not parts or parts[0] not in executable or fields.get("TryExec", name) not in executable or
            terminal not in ("true", "false") or (len(parts) > 1 and
            (len(parts) != 2 or parts[1] not in ("%f", "%F", "%u", "%U")))):
        return None
    return terminal == "true"


def read_desktop_files(channel, entries, *, discover=False):
    if len(entries) > 512 or any(not APP_NAME.fullmatch(name) for name in entries):
        raise ValueError("Unexpected desktop entry")

    def inspect(fd):
        status, info = filesystem_request(channel, 80, fd, limit=128)
        if status or len(info) != 128:
            return 0, 0
        mode, links, uid = struct.unpack_from("<III", info, 16)
        if uid or mode & 0o022 or (stat.S_ISREG(mode) and links != 1):
            return 0, 0
        return mode, struct.unpack_from("<Q", info, 48)[0]

    flags = 0o100000 | 0o4000
    parent = -100
    result = {}
    with contextlib.ExitStack() as stack:
        for component in (b"/usr\0", b"share\0", b"applications\0"):
            parent, _ = filesystem_request(channel, 56, parent, flags | 0o40000, body=component)
            if parent == -2:
                return {} if discover else dict.fromkeys(entries, "")
            if parent < 0:
                return {}
            stack.callback(filesystem_request, channel, 57, parent)
            if not stat.S_ISDIR(inspect(parent)[0]):
                return {} if discover else dict.fromkeys(entries, "")
        for name in entries:
            fd, _ = filesystem_request(channel, 56, parent, flags, body=name.encode("ascii") + b".desktop\0")
            if fd == -2 and not discover:
                result[name] = ""
            if fd < 0:
                continue
            try:
                mode, size = inspect(fd)
                if not stat.S_ISREG(mode) or not 0 < size <= MAX_DESKTOP:
                    continue
                count, data = filesystem_request(channel, 67, fd, size, limit=size)
                if count == len(data) == size:
                    parsed = desktop_launch(name, data) if discover else desktop_terms(data)
                    if parsed is not None:
                        result[name] = parsed
            finally:
                filesystem_request(channel, 57, fd)
    return result


def desktop_entries(channel, entries, *, extra=()):
    choices = COMMANDS | extra_commands(extra)
    if len(entries) > MAX_APPS or any(name not in choices for name in entries):
        raise ValueError("Unexpected desktop entry")
    return read_desktop_files(channel, entries)


def installed_apps(channel, files, verified, *, extra=()):
    if not verified or len(verified) > 512:
        raise ValueError("Installed apps require a verified desktop.")
    names = supported(files, verified, extra=extra)
    candidates = sorted(name for name, ok in verified.items() if ok and name not in COMMANDS and
                        name not in names and APP_NAME.fullmatch(name) and "/usr/bin/" + name in files)
    if not candidates or len(names) == MAX_APPS:
        return names, extra
    records = read_desktop_files(channel, candidates, discover=True)
    additions = tuple((name, terminal) for name, terminal in records.items()
                      if not terminal or "foot" in names)[:MAX_APPS - len(names)]
    extra = (*extra, *additions)
    return supported(files, verified, extra=extra), extra


def visible_entries(channel, entries, extra):
    visible = desktop_entries(channel, entries, extra=extra)
    for name, _ in extra:
        if name not in visible:
            raise ValueError(f"{name} has a hidden or invalid desktop entry.")
    return visible


def requests(buffer, data, names):
    lines = (buffer + data).split(b"\n")
    buffer = lines.pop()
    if len(buffer) > 63:
        raise ValueError("Oversized application request")
    result = []
    for line in lines:
        name = line.decode("ascii")
        if name not in names or not APP_NAME.fullmatch(name):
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
                try:
                    data = control.recv(512)
                except ConnectionResetError:
                    return
                if not data:
                    return
                buffer, pending = requests(buffer, data, entries)
                for name in pending:
                    if len(apps) < 8:
                        apps.append(Application(entries[name], command, root, cwd, errors, bus, session))
    finally:
        close_windows(session, apps)


@contextlib.contextmanager
def menu(names, command, root, cwd, errors, bus, session, *, writable=False, extra=()):
    entries = menu_commands(names, writable=writable, extra=extra)
    if not entries:
        yield None
        return
    parent, panel = socket.socketpair()
    with parent, panel, fork_connection(root.shell) as channel, concurrent.futures.ThreadPoolExecutor(1) as pool:
        visible = visible_entries(channel, entries, extra)
        if not visible:
            yield None
            return
        options = [[name, terms] if terms else name for name, terms in visible.items()]
        parent.sendall(json.dumps(options, separators=(",", ":")).encode("ascii") + b"\n")
        worker = pool.submit(serve, parent, {name: entries[name] for name in visible}, command, channel,
                             cwd, errors, bus, session)
        try:
            yield panel
        finally:
            panel.close()
            with contextlib.suppress(OSError):
                parent.shutdown(socket.SHUT_RD)
            worker.result(timeout=45)
