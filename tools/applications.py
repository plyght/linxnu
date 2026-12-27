import concurrent.futures
import configparser
import contextlib
import json
import os
import re
import select
import shlex
import signal
import socket
import stat
import struct
import subprocess
import time

from session import client_env, filesystem_request, start_shell

TERMINAL_ENV = b"LANG=C LC_CTYPE=C.UTF-8 HISTFILE=/dev/null "
FOOT_OPTIONS = (b" --config=/dev/null --override=workers=0 --override=tweak.max-shm-pool-size-mb=0 "
                b"--term=xterm-256color '--font=DejaVu Sans Mono:size=9' --log-no-syslog ")
INTERACTIVE = b"/usr/bin/bash --noprofile --norc -i"
FOOT = TERMINAL_ENV + b"foot" + FOOT_OPTIONS + INTERACTIVE
TERMINAL = TERMINAL_ENV + b"exec /usr/bin/foot" + FOOT_OPTIONS
XTERM = (TERMINAL_ENV + b"SHELL=/usr/bin/bash exec /usr/bin/xterm -ut -xrm '*ptyHandshake: false' "
         b"-tm 'quit ^- susp ^-' -tn xterm-256color -fn fixed -geometry 80x40+0+0 -e " + INTERACTIVE)
EDITORS = {"mg": b"/usr/bin/mg -n", "nano": b"/usr/bin/nano -I"}
DOCUMENT_EDITORS = {b"L": "l3afpad", b"G": "gnome-text-editor"}
GNOME_LAUNCHERS = {
    "org.gnome.Calendar": ("gnome-calendar", "%U"),
    "org.gnome.Chess": ("gnome-chess", "%U"),
    "org.gnome.Console": ("kgx",),
    "org.gnome.GHex": ("ghex", "%F"),
    "org.gnome.Loupe": ("loupe", "%U"),
    "org.gnome.Nautilus": ("nautilus", "--new-window", "%U"),
    "org.gnome.TextEditor": ("gnome-text-editor", "%U"),
    "org.gnome.baobab": ("baobab", "%U"),
    "org.gnome.clocks": ("gnome-clocks",),
    "org.gnome.font-viewer": ("gnome-font-viewer", "%u"),
}
LARGE_LAUNCHERS = {"org.gnome.Calculator", "org.gnome.FileRoller", "org.gnome.Nautilus", "org.gnome.TextEditor",
                   "org.gnome.baobab", "org.gnome.clocks"}
DEFAULT_DESKTOP = 16384
MAX_DESKTOP = 32768
MAX_LAUNCHERS = 512
MAX_INVENTORY = MAX_LAUNCHERS * (3 + 63 + DEFAULT_DESKTOP) + len(LARGE_LAUNCHERS) * (MAX_DESKTOP - DEFAULT_DESKTOP)
MAX_APPS = 32
MAX_RUNNING = 8
LAUNCH_ERRORS = (OSError, RuntimeError, ValueError, subprocess.SubprocessError)
STOP_SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
MISSING_SCHEMA = re.compile(rb"No GSettings schemas are installed|"
                            rb"Settings schema (?:'|\xe2\x80\x98)[a-zA-Z0-9._-]{1,255}"
                            rb"(?:'|\xe2\x80\x99) is not installed")
X11_SUPPORT = ("Xwayland", "xkbcomp")
APP_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,62}")
COMMANDS = {
    "foot": TERMINAL + INTERACTIVE,
    **{name: TERMINAL + editor + b" /tmp/note" for name, editor in EDITORS.items()},
    "nnn": TERMINAL + b"/usr/bin/nnn -Aco",
    "weston-simple-shm": b"exec /usr/bin/weston-simple-shm",
    "weston-simple-egl": b"exec /usr/bin/weston-simple-egl",
    "vkcube": b"exec /usr/bin/vkcube --wsi wayland",
    "weston-simple-vulkan": b"exec /usr/bin/weston-simple-vulkan",
    "es2gears_wayland": b"exec /usr/bin/es2gears_wayland",
    "vkgears": b"exec /usr/bin/vkgears -size 480x480",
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


def x11_client(names):
    names = iter(names)
    if next(names, None) in X11_SUPPORT:
        return False
    libraries = set(names)
    return "libwayland-client.so.0" not in libraries and not libraries.isdisjoint(("libX11.so.6", "libxcb.so.1"))


def linked_files(command):
    linked = subprocess.check_output([*command, "--list-commands"], stdin=subprocess.DEVNULL,
                                     env=client_env(), text=True, timeout=20)
    return set(linked.splitlines())


def available(command, verified=None, *, extra=()):
    return supported(linked_files(command), verified, extra=extra)


def menu_commands(names, *, writable=False, extra=(), x11=()):
    choices = COMMANDS | extra_commands(extra)
    if (len(names) > MAX_APPS or len(set(names)) != len(names) or any(name not in choices for name in names) or
            any(name not in names or terminal and "foot" not in names for name, terminal in extra)):
        raise ValueError("Invalid application list")
    entries = {name: choices[name] for name in names}
    if len(set(x11)) != len(x11) or any((name, False) not in extra for name in x11):
        raise ValueError("X11 applications require verified graphical commands")
    if "xterm" in x11:
        entries["xterm"] = XTERM
    if ("fish", True) in extra:
        if not writable:
            entries["fish"] = b"XDG_CACHE_HOME=$XDG_RUNTIME_DIR " + entries["fish"]
        private = b"" if writable else b" --private"
        entries["fish"] += b" -i" + private + b" -C 'status job-control none'"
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


def desktop_terms(data, *, personal=False):
    fields = desktop_fields(data)
    if fields is None:
        return None
    terms = {}
    for key in ("Name", "GenericName", "Keywords", "Comment"):
        text = fields.get(key, "")
        if "/" not in text and "\\" not in text:
            terms.update(dict.fromkeys(re.findall(r"[a-z0-9]+", text.lower())))
    search = " ".join(terms)[:320].rstrip()
    label = fields["Name"].strip()
    if (personal and re.fullmatch(r"[\w .,()+'-]{1,64}", label) and
            len(label.encode("utf-16-le")) <= 128 and len(json.dumps(label)) <= 98):
        return search, label
    return search


def desktop_limit(stem):
    return MAX_DESKTOP if stem in LARGE_LAUNCHERS else DEFAULT_DESKTOP


def desktop_command(data, *, stem=None):
    if len(data) > desktop_limit(stem):
        return None
    fields = desktop_fields(data)
    if fields is None or any(key in fields for key in ("OnlyShowIn", "NotShowIn", "Path")):
        return None
    parts = fields.get("Exec", "").split()
    if not parts:
        return None
    name = parts[0].removeprefix("/usr/bin/")
    terminal = fields.get("Terminal", "false")
    if (not APP_NAME.fullmatch(name) or fields.get("TryExec", name) not in (name, "/usr/bin/" + name) or
            terminal not in ("true", "false")):
        return None
    activation = fields.get("DBusActivatable", "false")
    if activation != "false":
        if activation != "true" or terminal != "false" or tuple(parts) != GNOME_LAUNCHERS.get(stem):
            return None
    elif len(parts) > 1 and (len(parts) != 2 or parts[1] not in ("%f", "%F", "%u", "%U")):
        return None
    return name, terminal == "true"


def desktop_launch(name, data):
    command = desktop_command(data)
    return command[1] if command and command[0] == name else None


def desktop_inventory(records, programs, *, personal=None):
    personal = personal or {}
    for group in (records, personal):
        if len(group) > MAX_LAUNCHERS or any(not APP_NAME.fullmatch(stem) for stem in group):
            raise ValueError("Invalid desktop inventory")
    records = records | personal
    programs = set(programs)
    matches = {}
    preferred = set()
    for stem, data in records.items():
        command = desktop_command(data, stem=stem)
        if command is None:
            continue
        name, terminal = command
        if name not in programs or (stem != name and name in records):
            continue
        metadata = desktop_terms(data, personal=stem in personal)
        matches[name] = (terminal, metadata) if name not in matches else None
        if stem in personal:
            preferred.add(name)
    order = sorted(matches, key=lambda name: (name not in preferred, name))
    eligible = {name: matches[name] for name in order if matches[name] is not None}
    return eligible, preferred.intersection(eligible)


def desktop_matches(records, programs, *, personal=None):
    return desktop_inventory(records, programs, personal=personal)[0]


def desktop_candidates(records, programs, *, personal=None):
    return {name: entry[0] for name, entry in desktop_matches(records, programs, personal=personal).items()}


def desktop_names(channel, parent):
    names = {}
    seen = 0
    while True:
        count, data = filesystem_request(channel, 61, parent, 32768, limit=32768)
        if count != len(data):
            return None
        if not count:
            return names
        offset = 0
        while offset < count:
            seen += 1
            if seen > 4096 or count - offset < 20:
                return None
            size, kind = struct.unpack_from("<HB", data, offset + 16)
            if size < 20 or size % 8 or offset + size > count:
                return None
            name, nul, _ = data[offset + 19:offset + size].partition(b"\0")
            if not nul:
                return None
            offset += size
            if not name.endswith(b".desktop") or not name.isascii():
                continue
            stem = name[:-8].decode("ascii")
            if not APP_NAME.fullmatch(stem):
                continue
            if stem in names or len(names) >= MAX_LAUNCHERS:
                return None
            names[stem] = kind in (0, 8)


def launcher_directory(channel, entries, owner, discover):
    device = None

    def inspect(fd):
        nonlocal device
        status, info = filesystem_request(channel, 80, fd, limit=128)
        if status or len(info) != 128:
            return 0, 0
        mode, links, uid = struct.unpack_from("<III", info, 16)
        if device is None:
            device = info[:8]
        if info[:8] != device or uid != owner or mode & 0o6022 or (stat.S_ISREG(mode) and links != 1):
            return 0, 0
        return mode, struct.unpack_from("<Q", info, 48)[0]

    flags = 0o100000 | 0o4000
    parent = -100
    result = {}
    start = (b".\0", b".local\0") if owner else (b"/usr\0",)
    with contextlib.ExitStack() as stack:
        for component in (*start, b"share\0", b"applications\0"):
            parent, _ = filesystem_request(channel, 56, parent, flags | 0o40000, body=component)
            if parent == -2:
                return {}
            if parent < 0:
                return {} if owner else None
            stack.callback(filesystem_request, channel, 57, parent)
            if not stat.S_ISDIR(inspect(parent)[0]):
                return {}
        names = desktop_names(channel, parent) if discover else dict.fromkeys(entries, True)
        if names is None:
            return None
        for name, regular in names.items():
            if not regular:
                result[name] = b""
                continue
            fd, _ = filesystem_request(channel, 56, parent, flags, body=name.encode("ascii") + b".desktop\0")
            if fd == -2 and not discover:
                continue
            result[name] = b""
            if fd < 0:
                continue
            try:
                mode, size = inspect(fd)
                if not stat.S_ISREG(mode) or not 0 < size <= desktop_limit(name):
                    continue
                count, data = filesystem_request(channel, 67, fd, size, limit=size)
                if count == len(data) == size:
                    result[name] = data
            finally:
                filesystem_request(channel, 57, fd)
    return result


def read_desktop_files(channel, entries, *, discover=False):
    if len(entries) > MAX_LAUNCHERS or any(not APP_NAME.fullmatch(name) for name in entries):
        raise ValueError("Unexpected desktop entry")
    records = launcher_directory(channel, entries, 0, discover)
    if records is None:
        return {}
    personal = {}
    uid, _ = filesystem_request(channel, 175)
    if 1000 <= uid <= 60000:
        status, user = filesystem_request(channel, 0x10001, uid, limit=33)
        size, path = filesystem_request(channel, 17, 0, 128, limit=128)
        if (not status and re.fullmatch(rb"[a-z_][a-z_0-9-]{0,31}\0", user) and
                size == len(path) and path == b"/home/" + user):
            personal = launcher_directory(channel, entries, uid, discover)
            if personal is None:
                return {}
    if discover:
        return desktop_matches(records, entries, personal=personal)
    records.update(personal)
    visible = {}
    for name in entries:
        terms = desktop_terms(records[name], personal=name in personal) if name in records else ""
        if terms is not None:
            visible[name] = terms
    return visible


def desktop_entries(channel, entries, *, extra=()):
    choices = COMMANDS | extra_commands(extra)
    if len(entries) > MAX_APPS or any(name not in choices for name in entries):
        raise ValueError("Unexpected desktop entry")
    return read_desktop_files(channel, entries)


def installed_apps(channel, files, verified, *, extra=(), x11_clients=()):
    if not verified or len(verified) > MAX_LAUNCHERS:
        raise ValueError("Installed apps require a verified desktop.")
    names = supported(files, verified, extra=extra)
    helpers = all(verified.get(name) and "/usr/bin/" + name in files for name in X11_SUPPORT)
    candidates = sorted(name for name, ok in verified.items() if ok and name != "bash" and name not in COMMANDS and
                        name not in X11_SUPPORT and
                        name not in names and APP_NAME.fullmatch(name) and "/usr/bin/" + name in files)
    if not candidates or len(names) == MAX_APPS:
        return names, extra, {}
    records = read_desktop_files(channel, candidates, discover=True)
    additions = tuple((name, terminal) for name, (terminal, _) in records.items()
                      if ("foot" in names if terminal else helpers or name not in x11_clients))[:MAX_APPS - len(names)]
    extra = (*extra, *additions)
    terms = {name: records[name][1] for name, _ in additions}
    return supported(files, verified, extra=extra), extra, terms


def discovered_menu(channel, command, verified, *, extra=(), x11=()):
    linked = subprocess.check_output([*command, "--list-command-libraries"], stdin=subprocess.DEVNULL,
                                     env=client_env(), text=True, timeout=20)
    files, clients = set(), set()
    for line in linked.splitlines():
        path, *libraries = line.split("\t")
        name = path.removeprefix("/usr/bin/")
        if name == path or not APP_NAME.fullmatch(name) or path in files:
            raise ValueError("Unexpected desktop command inventory")
        files.add(path)
        if x11_client((name, *libraries)):
            clients.add(name)
    names, selected, keywords = installed_apps(channel, files, verified, extra=extra, x11_clients=clients)
    automatic = tuple(name for name, terminal in selected[len(extra):] if not terminal and name in clients)
    return names, selected, keywords, (*x11, *automatic)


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
    display = None

    def __init__(self, line, command, root, cwd, errors, bus, session):
        self.stack = contextlib.ExitStack()
        self.failure = None
        self.missing_schema = False
        self.tail = b""
        try:
            self.stream, remote = socket.socketpair()
            self.stack.enter_context(self.stream)
            with remote, fork_connection(root) as channel:
                self.process = self.stack.enter_context(
                    start_shell(command, channel.fileno(), remote, cwd, errors, bus, session, False))
            self.stream.sendall(line + b"\n")
            self.stream.shutdown(socket.SHUT_WR)
            self.startup_until = time.monotonic() + 30
        except BaseException:
            self.stack.close()
            raise

    def streams(self):
        yield self.stream

    def service(self, ready):
        status = self.process.poll()
        starting = time.monotonic() <= self.startup_until
        if not starting:
            self.tail = b""
        if self.stream.fileno() >= 0 and (self.stream in ready or status is not None):
            try:
                data = self.stream.recv(16384 if status is None else 65536, socket.MSG_DONTWAIT)
                if not data:
                    self.stream.close()
                elif starting and not self.missing_schema:
                    sample = self.tail + data
                    self.missing_schema = bool(MISSING_SCHEMA.search(sample))
                    self.tail = b"" if self.missing_schema else sample[-320:]
            except BlockingIOError:
                pass
            except ConnectionResetError:
                self.stream.close()
        if status is None:
            return True
        if starting and status and not any(status in (-sig, 128 + sig) for sig in STOP_SIGNALS):
            self.failure = "settings" if self.missing_schema else "exit"
        self.tail = b""
        self.stack.close()
        return False


class XApplication(Application):
    def __init__(self, number, line, command, root, cwd, errors, bus, session):
        self.display = number
        self.bus = bus
        address = b":" + str(number).encode("ascii")
        self.client = None
        self.pending = (b"export DISPLAY=" + address + b"; " + line, command, root, cwd, errors, bus, session)
        self.closing = False
        self.deadline = time.monotonic() + 30
        selection = b" -clipboard" if getattr(session, "clipboard", None) is not None else b""
        super().__init__(b"exec /usr/bin/Xwayland " + address +
                         b" -shm -nolisten tcp -dumbSched -terminate -hidpi -geometry 1024x768" + selection,
                         command, root, cwd, errors, bus, session)

    def streams(self):
        yield self.stream
        if self.client is not None:
            yield self.client.stream

    def finish_client(self):
        try:
            if self.process.poll() is not None:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    self.client.process.wait(timeout=2)
        finally:
            self.client.stack.close()

    def service(self, ready):
        if self.client is not None and not self.closing and not self.client.service(ready):
            self.closing = True
            self.deadline = time.monotonic() + 3
        if not super().service(ready):
            if self.closing:
                self.failure = self.client.failure
            elif self.client is None or self.failure:
                self.failure = "display"
            return False
        if self.client is None:
            if self.bus.display_ready(self.display, self.process.pid):
                try:
                    self.client = Application(*self.pending)
                except LAUNCH_ERRORS:
                    self.failure = "start"
                    self.stack.close()
                    return False
                self.stack.callback(self.finish_client)
            elif time.monotonic() >= self.deadline:
                self.failure = "display"
                self.stack.close()
                return False
        elif self.closing and time.monotonic() >= self.deadline:
            self.failure = self.client.failure
            self.stack.close()
            return False
        return True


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


def document_handlers(entries, x11):
    graphical = {name for name, line in entries.items()
                 if name not in x11 and line == b"exec /usr/bin/" + name.encode("ascii")}
    if graphical.isdisjoint({"pcmanfm", "nautilus"}):
        return {}
    return {tag: name for tag, name in DOCUMENT_EDITORS.items() if name in graphical}


def document_command(path, editor):
    if (editor not in DOCUMENT_EDITORS.values() or not path.startswith(b"/") or len(path) > 1232 or
            any(part in (b"", b".", b"..") for part in path[1:].split(b"/"))):
        return None
    try:
        name = path.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not name.isprintable():
        return None
    return b"exec /usr/bin/" + editor.encode("ascii") + b" " + shlex.quote(name).encode("utf-8")


def launch_notice(queue, name, reason):
    line = json.dumps({"app": name, "reason": reason}, separators=(",", ":")).encode("ascii") + b"\n"
    if len(queue) + len(line) <= 4096:
        queue.extend(line)


def send_notices(control, queue):
    try:
        sent = control.send(queue, socket.MSG_DONTWAIT)
    except BlockingIOError:
        return True
    except ConnectionError:
        return False
    del queue[:sent]
    return bool(sent)


def open_document(channel, handlers, apps, command, root, cwd, errors, bus, session, notices):
    packet, files, flags, _ = socket.recv_fds(channel, 1233, 1)
    try:
        path = packet[1:]
        editor = handlers.get(packet[:1])
        line = document_command(path, editor)
        if not line or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or len(files) != 1:
            return
        with socket.socket(fileno=files[0]) as peer:
            files.clear()
            if select.select([peer], [], [], 0)[0]:
                return
            if len(apps) >= MAX_RUNNING:
                launch_notice(notices, editor, "limit")
                return
            fd, _ = filesystem_request(root, 56, -100, 0o10100000, body=path + b"\0")
            if fd < 0:
                return
            try:
                status, info = filesystem_request(root, 80, fd, limit=128)
                if status or len(info) != 128 or not stat.S_ISREG(struct.unpack_from("<I", info, 16)[0]):
                    return
            finally:
                filesystem_request(root, 57, fd)
            try:
                app = Application(line, command, root, cwd, errors, bus, session)
            except LAUNCH_ERRORS:
                launch_notice(notices, editor, "start")
                return
            apps[app] = editor
            with contextlib.suppress(OSError):
                peer.sendall(b"O")
    finally:
        for fd in files:
            os.close(fd)


def serve(control, entries, command, root, cwd, errors, bus, session, x11=(), documents=None):
    buffer = b""
    notices = bytearray()
    apps = {}
    handlers = document_handlers(entries, x11)
    try:
        while True:
            sockets = [control, *(stream for app in apps for stream in app.streams() if stream.fileno() >= 0)]
            if documents is not None:
                sockets.append(documents)
            ready, writable, _ = select.select(sockets, [control] if notices else [], [], 0.25 if apps else None)
            if writable and not send_notices(control, notices):
                return
            for app, name in list(apps.items()):
                if not app.service(ready):
                    del apps[app]
                    if app.failure:
                        launch_notice(notices, name, app.failure)
            if documents in ready:
                open_document(documents, handlers, apps, command, root, cwd, errors, bus, session, notices)
            if control in ready:
                try:
                    data = control.recv(512)
                except ConnectionResetError:
                    return
                if not data:
                    return
                buffer, pending = requests(buffer, data, entries)
                for name in pending:
                    if len(apps) >= MAX_RUNNING:
                        launch_notice(notices, name, "limit")
                        break
                    args = (entries[name], command, root, cwd, errors, bus, session)
                    try:
                        if name in x11:
                            used = {app.display for app in apps}
                            number = next(i for i in range(1, MAX_RUNNING + 1) if i not in used)
                            app = XApplication(number, *args)
                        else:
                            app = Application(*args)
                    except LAUNCH_ERRORS:
                        launch_notice(notices, name, "display" if name in x11 else "start")
                    else:
                        apps[app] = name
    finally:
        close_windows(session, apps)


@contextlib.contextmanager
def menu(names, command, root, cwd, errors, bus, session, *, writable=False, extra=(), keywords=None, x11=()):
    entries = menu_commands(names, writable=writable, extra=extra, x11=x11)
    if not entries:
        yield None
        return
    parent, panel = socket.socketpair()
    with parent, panel, fork_connection(root.shell) as channel, concurrent.futures.ThreadPoolExecutor(1) as pool:
        visible = visible_entries(channel, entries, extra)
        if not visible:
            yield None
            return
        if keywords:
            for name in visible:
                if not visible[name] and name in keywords:
                    visible[name] = keywords[name]
        options = []
        for name, info in visible.items():
            if isinstance(info, tuple):
                options.append([name, *info])
            else:
                options.append([name, info] if info else name)
        parent.sendall(json.dumps(options, separators=(",", ":")).encode("ascii") + b"\n")
        commands = {name: entries[name] for name in visible}
        supported = document_handlers(commands, x11)
        with bus.documents(session) if supported else contextlib.nullcontext() as documents:
            worker = pool.submit(serve, parent, commands, command, channel,
                                 cwd, errors, bus, session, x11, documents)
            try:
                yield panel
            finally:
                panel.close()
                with contextlib.suppress(OSError):
                    parent.shutdown(socket.SHUT_RD)
                worker.result(timeout=45)
