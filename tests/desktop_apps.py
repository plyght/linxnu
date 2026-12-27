import concurrent.futures
import json
import os
import shlex
import socket
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import Mock, patch

from app_menu import choose, click, closed, open_menu, search_rows
from applications import (TERMINAL, Application, available, launch_notice, menu_commands, requests, send_notices,
                          serve, supported)
from desktop_commands import KEYS, WIDTH, bash_prompt, captures, dismiss, locked, require, send_input, type_line
from desktop_files import terminal as file_view
from foot import focused
from launch import desktop_clients
from private_bus import session_bus
from session import desktop, root_image, session_owner, shared_root
from volumes import digest


def check_requests():
    check_extra_apps()
    check_launch_notices()
    vulkan = {"vkcube": b"exec /usr/bin/vkcube --wsi wayland",
              "weston-simple-vulkan": b"exec /usr/bin/weston-simple-vulkan",
              "vkgears": b"exec /usr/bin/vkgears -size 480x480"}
    binaries = {"/usr/bin/" + name for name in (*vulkan, "vulkaninfo")}
    require(menu_commands(supported(binaries)) == vulkan, "Missing Vulkan application or unexpected diagnostic")
    for name, command in vulkan.items():
        names = supported(binaries, {app: app == name for app in vulkan})
        require(menu_commands(names) == {name: command} and
                requests(b"", name.encode() + b"\n", names) == (b"", [name]),
                "Vulkan launch did not require the selected Wayland client")
    linked = {"/usr/bin/" + name for name in ("foot", "mg", "nnn", "weston-simple-shm")}
    names = supported(linked)
    require(names == ("foot", "mg", "nnn", "weston-simple-shm"), "Missing file manager")
    require(not supported(linked, {}), "Unverified launch options appeared in the menu")
    writable = menu_commands(names, writable=True)
    readonly = menu_commands(names)
    require(readonly["mg"] == TERMINAL + b"/usr/bin/mg -n /tmp/note", "Read-only editor lost its temporary note")
    require(writable == readonly | {"mg": b"umask 077; " + TERMINAL + b'/usr/bin/mg -n "$HOME/linxnu-note"'},
            "Writable editor must use the Linux home without changing other launch commands")
    both = linked | {"/usr/bin/nano"}
    nano = supported(both, {"foot": True, "mg": False, "nano": True, "nnn": True})
    require(nano == ("foot", "nano", "nnn"), "Files lost the installed Nano editor")
    require(supported(both - {"/usr/bin/foot"}) == ("weston-simple-shm",), "Editor offered without Foot")
    require(menu_commands(nano)["nano"] == TERMINAL + b"/usr/bin/nano -I /tmp/note",
            "Read-only Nano tried to open the installed note")
    note = menu_commands(nano, writable=True)
    require(note["nano"] == b"umask 077; " + TERMINAL + b'/usr/bin/nano -I "$HOME/linxnu-note"' and
            b"EDITOR='/usr/bin/nano -I' NNN_OPENER='/usr/bin/nano -I'" in note["nnn"],
            "Nano did not target the mounted home or Files used an unavailable editor")
    require(b"EDITOR='/usr/bin/mg -n'" in menu_commands(supported(both))["nnn"], "Files changed its preferred editor")
    for incomplete in (("nnn",), ("foot", "nnn"), ("nano", "nnn"), ("nano",)):
        try:
            menu_commands(incomplete, writable=True)
        except ValueError:
            continue
        raise ValueError("Accepted missing terminal or editor dependency")
    for program in ("foot", "mg", "nnn"):
        reduced = supported(linked - {"/usr/bin/" + program})
        verified = {name: name != program for name in names}
        require(supported(linked, verified) == reduced, "An unverified dependency appeared in the menu")
        require("nnn" not in reduced and "weston-simple-shm" in reduced, "Wrong dependencies for nnn")
        require(tuple(menu_commands(reduced, writable=True)) == reduced, "Writable menu added an unavailable app")
        try:
            requests(b"", b"nnn\n", reduced)
        except ValueError:
            continue
        raise ValueError(f"Started nnn without {program}")
    tail, result = requests(b"", b"fo", names)
    require(tail == b"fo" and not result, "Partial application name escaped the buffer")
    tail, result = requests(tail, b"ot\nmg\nnnn\nwest", names)
    require(tail == b"west" and result == ["foot", "mg", "nnn"], "Merged requests were lost")
    for invalid in (b"nnn /tmp\n", b"mg /tmp/a\n", b"mg;exit\n", b"\n", b"/usr/bin/foot\n", b"weston-simple-egl\n",
                    b"mg\0\n", b"\xff\n", b"x" * 64):
        for entries in (readonly, writable):
            try:
                requests(b"", invalid, entries)
            except ValueError:
                continue
            raise ValueError(f"Accepted unexpected request {invalid!r}")
    print("PASS partial and combined app requests, refused arguments and unavailable programs")


def check_launch_notices():
    queue = bytearray()
    for _ in range(200):
        launch_notice(queue, "foot", "limit")
    line = b'{"app":"foot","reason":"limit"}\n'
    require(0 < len(queue) <= 4096 and queue == line * (len(queue) // len(line)), "Truncated application notice")
    slow = Mock()
    slow.send.side_effect = [BlockingIOError(), 3, BrokenPipeError()]
    original = bytes(queue)
    require(send_notices(slow, queue) and queue == original and send_notices(slow, queue) and queue == original[3:]
            and not send_notices(slow, queue), "Blocked, duplicated or lost part of a launch notice")
    require(all(call.args[1] == socket.MSG_DONTWAIT for call in slow.send.call_args_list), "Blocking panel write")

    command = [sys.executable, "-ISB", "-c", "import sys; data = sys.stdin.buffer.readline(); "
               "sys.stdout.buffer.write(data); sys.exit(int(data[:1]))"]
    schema = b"Settings schema 'org.gnome.nautilus.preferences' is not installed"
    entries = {"nautilus": b"1" + schema, "xeyes": b"1", "foot": b"1private document name"}
    control, panel = socket.socketpair()
    replies = [OSError(), OSError(), (0, b""), (0, b"")]
    with control, panel, patch("applications.filesystem_request", side_effect=replies), \
            concurrent.futures.ThreadPoolExecutor(1) as pool:
        panel.settimeout(8)
        worker = pool.submit(serve, control, entries, command, None, None, None, None, None, ("xeyes",))
        try:
            with panel.makefile("rb") as stream:
                for name, reason in (("foot", "start"), ("xeyes", "display"),
                                     ("nautilus", "settings"), ("foot", "exit")):
                    panel.sendall(name.encode("ascii") + b"\n")
                    require(json.loads(stream.readline(128)) == {"app": name, "reason": reason},
                            "Wrong app failure reason or leaked process output")
        finally:
            panel.shutdown(socket.SHUT_WR)
        worker.result(timeout=5)
    with patch("applications.filesystem_request", return_value=(0, b"")):
        for line, expired in ((b"0" + schema, False), (b"1", True)):
            app = Application(line, command, None, None, None, None, None)
            with app.stack:
                app.process.wait(timeout=8)
                if expired:
                    app.startup_until = 0
                require(not app.service(()) and app.failure is None, "Reported a normal or late exit at startup")
    print("PASS bounded Pond launch notices, private failures and normal exits")


def check_extra_apps():
    graphical = (("xterm", False),)
    line = menu_commands(("xterm",), extra=graphical, x11=("xterm",))["xterm"]
    require(b"exec /usr/bin/xterm -ut " in line and line.endswith(b"-e /usr/bin/bash --noprofile --norc -i"),
            "Xterm did not start a private Bash session")
    require(menu_commands(("xterm",), extra=graphical)["xterm"] == b"exec /usr/bin/xterm",
            "An ordinary launch was redirected into Xwayland")
    require(menu_commands(("fish",), extra=(("fish", False),))["fish"] == b"exec /usr/bin/fish",
            "Fish outside Foot received interactive session options")
    for writable in (False, True):
        line = menu_commands(("foot", "fish"), writable=writable, extra=(("fish", True),))["fish"]
        flags = [] if writable else ["--private"]
        prefix = (b"" if writable else b"XDG_CACHE_HOME=$XDG_RUNTIME_DIR ") + TERMINAL
        require(line.startswith(prefix) and shlex.split(line[len(prefix):].decode("ascii")) ==
                ["/usr/bin/fish", "-i", *flags, "-C", "status job-control none"],
                "Fish changed its job control command or history mode")
    extra = (("weston-smoke", False), ("lua", True))
    files = {"/usr/bin/foot", "/usr/bin/lua", "/usr/bin/weston-smoke", "/usr/bin/cat"}
    verified = dict.fromkeys(("foot", "lua", "weston-smoke", "bashbug"), True)
    names = supported(files, verified, extra=extra)
    require(names == ("foot", "weston-smoke", "lua"), "Lost verified apps or included an unrequested program")
    require(supported(files, verified) == ("foot",), "Extra apps became permanent")
    require(supported({"/usr/bin/weston-smoke"}, verified, extra=extra[:1]) == ("weston-smoke",),
            "A standalone app required Foot")
    for writable in (False, True):
        menu = menu_commands(names, writable=writable, extra=extra)
        require(menu["lua"] == TERMINAL + b"/usr/bin/lua" and menu["weston-smoke"] == b"exec /usr/bin/weston-smoke",
                "App launch changed executable paths or added arguments")
        require(requests(b"we", b"ston-smoke\nlua\n", menu) == (b"", ["weston-smoke", "lua"]),
                "Pond did not route the additional apps")
        for bad in (b"cat\n", b"lua -v\n", b"/usr/bin/lua\n", b"lua;exit\n"):
            try:
                requests(b"", bad, menu)
            except ValueError:
                continue
            raise ValueError("Unexpected arguments or unrequested command accepted")
    for paths, matches, options in ((files, None, extra), (files, verified | {"lua": False}, extra),
                                    (files, verified | {"foot": False}, extra), (files - {"/usr/bin/lua"}, verified, extra),
                                    (files - {"/usr/bin/foot"}, verified, extra), (files, verified, (("bashbug", False),)),
                                    (files, verified, (("cat", False),)), (files, verified, (("foot", False),)),
                                    (files, verified, extra + (("lua", False),))):
        try:
            supported(paths, matches, extra=options)
        except ValueError:
            continue
        raise ValueError("Accepted an unavailable app, script, duplicate or missing terminal")
    additional = tuple((f"app{i}", False) for i in range(32))
    paths = files | {"/usr/bin/" + name for name, _ in additional}
    matches = verified | {name: True for name, _ in additional}
    require(len(supported(paths, matches, extra=additional[:-1])) == 32, "Valid menu limit refused")
    try:
        supported(paths, matches, extra=additional)
    except ValueError:
        pass
    else:
        raise ValueError("Exceeded Pond menu limit")
    print("PASS opt-in Pond programs, executable checks, required Foot and bounded launch requests")


def search_menu(session, stream, panel, shell, original, count):
    def keys(*codes):
        send_input(session.seat, [(1, code, state) for code in codes for state in (1, 0)])

    click(session, 48, 16)
    search_rows(session, stream, count, 0)
    keys(108)
    search_rows(session, stream, count, 1)
    keys(103)
    search_rows(session, stream, count, 0)
    type_line(session.seat, "zz")
    search_rows(session, stream, 1, None)
    keys(1)
    closed(session, stream)
    require(len(session.request("Windows")["Windows"]) == 1, "An unmatched query opened a window")
    click(session, 48, 16)
    search_rows(session, stream, count, 0)
    keys(*(KEYS[c] for c in "shm way"))
    search_rows(session, stream, 1, 0)
    click(session, 96, 120)
    closed(session, stream)
    demo = focused(session, panel, shell, "org.freedesktop.weston.simple-shm", 2)
    session.request({"Action": {"CloseWindow": {"id": demo["id"]}}})
    restored = focused(session, panel, shell, "org.quickshell", 1)
    require(restored["id"] == original["id"], "Closing a search result lost the original window")
    print("PASS Pond app search navigated, rejected empty results and opened the filtered Wayland demo", flush=True)


def files(session, stream, panel, shell, original):
    type_line(session.seat, "files nnn")
    closed(session, stream)
    manager = focused(session, panel, shell, "foot", 2)
    require(manager["workspace_id"] == original["workspace_id"], "Files opened on the wrong workspace")
    file_view(stream, shell, picker=True)
    for keys in ("hh/usr", "/lib", "/os-release"):
        type_line(session.seat, keys)
    deadline = time.monotonic() + 65
    white = bytes.fromhex("ffffffff")
    for frame in stream:
        if frame.count(white, 96 * WIDTH * 4) > 3000 and frame.count(white, 96 * WIDTH * 4, 300 * WIDTH * 4) > 600:
            break
        require(time.monotonic() < deadline, "The file manager did not open the release file in Mg")
    send_input(session.seat, [(1, 29, 1), *((1, KEYS[c], value) for c in "xc" for value in (1, 0)), (1, 29, 0)])
    file_view(stream, shell, picker=True, entry=True)
    send_input(session.seat, [(1, KEYS["q"], value) for value in (1, 0)])
    restored = focused(session, panel, shell, "org.quickshell", 1)
    require(restored["id"] == original["id"], "Closing Files lost the original window")
    print("PASS Pond launched nnn, opened an installed file in Mg and returned to Bash", flush=True)


def exercise(cwd, image, frames, errors, compositor, panel, bash, daemon, *, search):
    extra = (("lua", True),) if search else ()
    expected = ("foot", "mg", "nnn", "weston-simple-shm", "lua") if search else (
        "foot", "mg", "weston-simple-shm", "weston-simple-egl")
    with shared_root(bash, image, cwd, errors, user="linxnu") as root, session_bus(
            daemon, cwd, errors, identity=session_owner(root, "linxnu")) as bus, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        if search:
            from partition_reader import check_commands
            names = available(bash, check_commands(root), extra=extra)
        else:
            names = available(bash)
        require(names == expected, "Incomplete application menu")
        stream = captures(frames, niri, latest=True)
        background = dismiss(session, stream, next(stream))[:4]
        with desktop_clients(session, root, bus, cwd, errors, bash, panel, applications=names, extra=extra) as (qs, shell):
            original = focused(session, qs, shell, "org.quickshell", 1)
            bash_prompt(stream, shell, qs)
            if search:
                search_menu(session, stream, qs, shell, original, len(names))

                def reopen():
                    updated = captures(frames, niri, fresh=True, latest=True)
                    bash_prompt(updated, shell, qs, empty=background)
                    click(session, 48, 16)
                    search_rows(session, updated, len(names), 0)
                    return updated

                stream = reopen()
                type_line(session.seat, "lua")
                closed(session, stream)
                lua = focused(session, qs, shell, "foot", 2)
                require(lua["workspace_id"] == original["workspace_id"], "Lua opened on the wrong workspace")
                type_line(session.seat, 'io.open("/tmp/linxnu-lua","w"):write(6*7):close()', interval=0.025)
                type_line(session.seat, "os.exit()")
                restored = focused(session, qs, shell, "org.quickshell", 1)
                require(restored["id"] == original["id"], "Closing Lua lost the original Bash window")
                files(session, reopen(), qs, shell, original)
                stream = reopen()
                type_line(session.seat, "edit mg")
            else:
                open_menu(session, stream, len(names))
                choose(session, names.index("mg"))
            closed(session, stream)
            editor = focused(session, qs, shell, "foot", 2)
            require(editor["workspace_id"] == original["workspace_id"], "Mg opened on the wrong workspace")
            deadline = time.monotonic() + 65
            for frame in stream:
                bar = frame.count(bytes.fromhex("ffffffff"), 96 * WIDTH * 4)
                if bar > 3000 and frame.count(bytes.fromhex("242424ff")) > 180000:
                    break
                require(time.monotonic() < deadline, "The Mg status bar did not appear")
            print("PASS Pond opened Mg beside the running Bash window", flush=True)
            type_line(session.seat, "nested note")
            send_input(session.seat, [(1, 29, 1), *((1, KEYS[c], value) for c in "xsxc" for value in (1, 0)),
                                      (1, 29, 0)])
            restored = focused(session, qs, shell, "org.quickshell", 1)
            require(restored["id"] == original["id"], "Application launch replaced the Bash window")
            bash_prompt(captures(frames, niri, fresh=True, latest=True), shell, qs, empty=background)
            if search:
                type_line(session.seat, 'test -O /tmp/linxnu-lua && test "$(cat /tmp/linxnu-lua)" = 42 || exit 45',
                          interval=0.05)
            type_line(session.seat, 'test "$USER" = linxnu && test "$PWD" = /home/linxnu && '
                      'test -O /tmp/note && test "$(cat /tmp/note)" = "nested note" && exit 43; exit 44',
                      interval=0.05)
            require(shell.wait(timeout=40) == 43, "Bash could not read the document saved in Mg")
            require(niri.poll() is None and qs.poll() is None, "Exiting the editor also closed the desktop")
            if search:
                print("PASS opt-in ARM64 Lua ran in Foot and Bash read its result from the same mount", flush=True)
            print("PASS original non-root Bash owned and read the exact saved document on the same mount", flush=True)


def run(path, *args, search=False):
    check_requests()
    require(len(args) >= 4, "Expected Niri, Quickshell, Linux root and dbus-daemon")
    commands = [[*args[:-4], Path(binary).resolve()] for binary in args[-4:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        with root_image(path) as image:
            before = digest(path)
            try:
                exercise(cwd, image, frames, errors, *commands, search=search)
            except Exception:
                sys.stderr.buffer.write(os.pread(errors.fileno(), 16384, 0))
                raise
            locked(path)
        log = os.pread(errors.fileno(), 1 << 20, 0)
        require(log.count(b" unmounted, ") == 1 and b"Exiting due to IPC request" in log, "Unclean menu shutdown")
        require(b"/run/user/1100/quickshell/by-id/" in log and b"ERROR quickshell.paths" not in log,
                "The panel could not use the private Linux runtime directory")
        require(b"WARN scene" not in log, "QML error in the application menu")
        require(not os.listdir(cwd) and before == digest(path), "Host directory or Linux root changed")


if __name__ == "__main__":
    search = sys.argv[1:2] == ["--search"]
    args = sys.argv[2:] if search else sys.argv[1:]
    run(Path(args[0]), *args[1:], search=search)
