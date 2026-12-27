import contextlib
import struct
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_session import HEIGHT, LAYER, WIDTH, require, send_input
from applications import (MAX_DESKTOP, desktop_candidates, desktop_entries, desktop_launch, desktop_matches,
                          desktop_names, desktop_terms, installed_apps, launcher_directory, menu_commands, x11_client)


MENU = dict(LAYER, namespace="linxnu-apps-winit", layer="Overlay", keyboard_interactivity="Exclusive")


def check_inventory():
    require(x11_client(("xeyes", "libX11.so.6")) and x11_client(("xwininfo", "libxcb.so.1")) and
            not x11_client(("xkbcomp", "libX11.so.6")) and not x11_client(("Xwayland", "libxcb.so.1")) and
            not x11_client(("niri", "libxcb.so.1", "libwayland-client.so.0")),
            "Wrong X11 helper or client classification")
    entry = b"[Desktop Entry]\nType=Application\nName=Menu\nExec="
    direct = entry + b"fuzzel %F\nTerminal=true"
    alias = entry + b"/usr/bin/fuzzel\nTryExec=fuzzel"
    aliases = {"org.example.Menu": alias}
    programs = ("fuzzel", "wmenu")
    with patch("applications.read_desktop_files", return_value={"fuzzel": (False, "menu"), "wmenu": (True, "menu")}):
        names, extra, terms = installed_apps(None, {"/usr/bin/" + name for name in programs}, dict.fromkeys(programs, True))
        require(names == ("fuzzel",) and extra == (("fuzzel", False),) and terms == {"fuzzel": "menu"},
                "Missing alias search terms or terminal without Foot")
    require(desktop_candidates(aliases, programs) == {"fuzzel": False} and
            desktop_candidates(aliases | {"wmenu": entry + b"wmenu %u\nTerminal=true"}, programs) ==
            {"fuzzel": False, "wmenu": True}, "Desktop IDs lost verified programs")
    require(not desktop_candidates(aliases, ("wmenu",)) and
            not desktop_candidates(aliases | {"org.example.Other": direct}, programs) and
            not desktop_candidates(aliases | {"org.example.Other": alias}, programs),
            "Accepted missing or ambiguous installed apps")
    for data in (b"", b"invalid", direct + b"\nHidden=true", direct + b"\nNoDisplay=true", entry + b"fuzzel -d"):
        require(not desktop_candidates(aliases | {"fuzzel": data}, programs),
                "A different desktop ID overrode an invalid or hidden entry")
    for records in ({"fuzzel": direct} | aliases, aliases | {"fuzzel": direct}):
        require(desktop_candidates(records, programs) == {"fuzzel": True}, "Lost direct entry precedence")
    for value in (b"fuzzel --option", b"env fuzzel", b"/tmp/fuzzel", b"wmenu\nTryExec=fuzzel", b"fuzzel;wmenu"):
        require(not desktop_candidates({"org.example.Menu": entry + value}, programs), "Unsafe desktop alias")

    def record(name, kind=8):
        size = (20 + len(name) + 7) & ~7
        return (struct.pack("<QQHB", 1, 0, size, kind) + name).ljust(size, b"\0")

    def scan(*pages):
        with patch("applications.filesystem_request", side_effect=[(len(p), p) for p in (*pages, b"")]):
            return desktop_names(None, 4)

    launcher = record(b"org.example.Menu.desktop")
    other = record(b"fuzzel.desktop", 10) + record(b".", 4) + record(b"other") + record(b"..", 4)
    require(scan(launcher, other) == {"org.example.Menu": True, "fuzzel": False}, "Incorrect directory scan")
    page = record(b"ignored") * 1024
    entries = b"".join(record(f"app{i}.desktop".encode()) for i in range(512))
    require(len(scan(entries)) == 512 and not scan(entries, launcher) and not scan(launcher, page, page, page, page),
            "Unbounded desktop inventory")
    for malformed in (launcher, launcher[:-1], bytes(24), b"bad", record(b"1234").replace(b"1234\0", b"12345")):
        require(not scan(launcher, malformed), "Accepted duplicate or truncated directory metadata")
    print("PASS installed desktop IDs, direct entry precedence and bounded directory reads")


def check_personal():
    from home_browser import Mounted

    default = b"[Desktop Entry]\nType=Application\nName=Default\nExec=fish\n"
    custom = b"[Desktop Entry]\nType=Application\nName=My Shell\nKeywords=Command;Prompt;\nExec=fish\nTerminal=true\n"
    system = {"fish": default, "alpha": default.replace(b"fish", b"alpha")}
    alias = {"org.example.Shell": default}
    require(desktop_matches(alias, ("fish",), personal={"org.example.Shell": custom}) ==
            {"fish": (True, ("my shell command prompt", "My Shell"))}, "Missing personal alias label")
    for label in ("<b>Rich</b>", "Z" * 65, "Z" * 63 + "𐐀", "雪" * 17, "Direction\u202e", "/home/other"):
        data = custom.replace(b"My Shell", label.encode())
        require(isinstance(desktop_terms(data, personal=True), str), "Unsafe or oversized menu label")
    for data in (b"", b"bad", custom + b"Hidden=true\n", custom + b"NoDisplay=true\n",
                 custom.replace(b"Exec=fish", b"Exec=fish --command"), custom.replace(b"Exec=fish", b"Exec=/tmp/fish")):
        require(not desktop_matches(alias, ("fish",), personal={"org.example.Shell": data}) and
                not desktop_matches(alias, ("fish",), personal={"fish": data}),
                "A hidden or invalid personal launcher exposed a lower entry")
    require(not desktop_matches(system, ("fish",), personal={"fish": custom.replace(b"fish", b"other")}),
            "An unprepared personal executable took over a verified command")
    with tempfile.TemporaryDirectory() as folder, contextlib.closing(Mounted(folder)) as home:
        apps = Path(folder, ".local/share/applications")
        apps.mkdir(parents=True)
        file = apps / "fish.desktop"
        file.write_bytes(custom)

        def directory(channel, entries, owner, discover):
            if not owner:
                return dict(system)
            return launcher_directory(channel, entries, owner, discover)

        extra = (("fish", False),)
        with patch("applications.launcher_directory", directory), patch("applications.filesystem_request", home.request):
            require(desktop_entries(None, ("fish",), extra=extra) == {"fish": ("my shell command prompt", "My Shell")},
                    "The personal launcher lost its search terms")
            if hasattr(home.lib, "getdents64"):
                verified = dict.fromkeys(("foot", "fish", "alpha", "lua"), True)
                paths = {"/usr/bin/" + name for name in verified}
                names, selected, terms = installed_apps(None, paths, verified, extra=(("lua", True),))
                require(names == ("foot", "lua", "fish", "alpha") and
                        selected == (("lua", True), ("fish", True), ("alpha", False)) and
                        terms["fish"] == ("my shell command prompt", "My Shell"),
                        "Lost terminal or personal launcher priority")
                require(installed_apps(None, paths, verified, extra=extra)[1][0] == ("fish", False),
                        "A personal launcher changed an explicit request")
                require("fish" not in installed_apps(None, paths, verified | {"foot": False})[0],
                        "A personal terminal app bypassed Foot verification")
            for changed in (home.foreign, home.other):
                changed.add(file.stat().st_ino)
                require(not desktop_entries(None, ("fish",), extra=extra), "Untrusted personal desktop metadata")
                changed.clear()
            file.unlink()
            file.symlink_to("missing.desktop")
            require(not desktop_entries(None, ("fish",), extra=extra), "Followed personal launcher symlink")
            file.unlink()
            require(desktop_entries(None, ("fish",), extra=extra) == {"fish": "default"},
                    "Missing personal launcher suppressed the system entry")
    print("PASS account launcher priority, terminal selection, search and hidden desktop IDs")


def check_metadata():
    check_inventory()
    check_personal()
    check_gnome_launchers()
    check_more_launchers()
    entry = b"[Desktop Entry]\nType=Application\nName=nnn\n"
    data = (entry + b"Comment=Terminal file manager\nExec=nnn %f\nTerminal=true\n"
            b"Keywords=File;Manager;Management;Explorer;Launcher\n")
    words = desktop_terms(data)
    require(words == "nnn file manager management explorer launcher terminal", "Lost installed desktop search terms")
    require(desktop_terms(entry + b"GenericName=Prompt\nKeywords=3D;\nHidden=false\nNoDisplay=false\n") ==
            "nnn prompt 3d", "Incorrect desktop keywords or visibility")
    require(desktop_terms(entry + b"Name[fr]=Autre\nComment=/home/private\nExec=anything --command\n"
                          b"[Desktop Action Open]\nName=New\nHidden=true\n") == "nnn",
            "Unrelated desktop fields reached search")
    for suffix in (b"Hidden=true", b"NoDisplay=true", b"NoDisplay=bad", b"Name=other", b"broken",
                   b"Hidden=false\nHidden=true", b"Keywords=\xff", b"Comment=\0", b"Comment=\x1b[3m"):
        require(desktop_terms(entry + suffix) is None, "Accepted a hidden or malformed desktop entry")
    for data in (b"", b"Name=nnn", b"[Desktop Entry]\nType=Link\nName=nnn\n",
                 b"[Desktop Entry]\nType=Application\n", entry + b"Comment=" + b"x" * MAX_DESKTOP):
        require(desktop_terms(data) is None, "Accepted an incomplete or oversized desktop entry")
    require(len(desktop_terms(entry + b"Keywords=" + b"x" * 2048)) == 320, "Unbounded search terms")
    require(desktop_launch("nnn", data=entry + b"Exec=nnn %f\nTerminal=true") is True and
            desktop_launch("nnn", entry + b"Exec=/usr/bin/nnn\nTryExec=nnn") is False,
            "Trusted desktop command or terminal choice was lost")
    for arguments in (b"", b"other", b"nnn;x", b"nnn %i", b"nnn %f %u", b"nnn --launch", b"/tmp/nnn",
                      b"sh -c nnn", b"nnn\nTryExec=other", b"nnn\nTerminal=yes", b"nnn\nPath=/tmp",
                      b"nnn\nDBusActivatable=true", b"nnn\nHidden=true", b"nnn\nOnlyShowIn=GNOME;"):
        require(desktop_launch("nnn", entry + b"Exec=" + arguments) is None,
                "Accepted a launcher that needs different execution semantics")
    try:
        desktop_entries(None, ("../other",))
    except ValueError:
        pass
    else:
        raise ValueError("Unverified desktop file requested")
    print("PASS mounted application search terms, visibility and malformed desktop records")


def check_gnome_launchers():
    entry = b"[Desktop Entry]\nType=Application\nName=Files\nDBusActivatable=true\nExec="
    files = entry + b"nautilus --new-window %U"
    editor = entry.replace(b"Files", b"Text Editor") + b"gnome-text-editor %U"
    launchers = {"org.gnome.Nautilus": files.ljust(17332), "org.gnome.TextEditor": editor}
    programs = ("gnome-text-editor", "nautilus")
    candidates = desktop_candidates(launchers, programs)
    require(candidates == dict.fromkeys(programs, False) and
            menu_commands(programs, extra=tuple(candidates.items())) ==
            {name: b"exec /usr/bin/" + name.encode() for name in programs},
            "GNOME launchers must use only the verified executable")
    require(desktop_candidates(launchers, ("nautilus",)) == {"nautilus": False} and
            not desktop_candidates(launchers | dict.fromkeys(programs, b""), programs),
            "GNOME discovery ignored missing programs or same-name launchers")
    for stem, data in (("org.gnome.Nautilus", editor), ("org.gnome.TextEditor", files),
                       ("org.example.Files", files), ("org.example.Editor", editor)):
        require(not desktop_candidates({stem: data}, programs), "Changed GNOME launcher identity was accepted")
    for stem, data in (("org.gnome.Nautilus", files), ("org.gnome.TextEditor", editor)):
        for changed in (data + b" --extra", data.replace(b"%U", b"%f"), data.replace(b"true", b"maybe"),
                        data + b"\nPath=/tmp", data + b"\nTerminal=true", data + b"\nHidden=true",
                        data + b"\nTryExec=other", data + b"\nOnlyShowIn=GNOME;", data.ljust(MAX_DESKTOP + 1)):
            require(not desktop_candidates({stem: changed}, programs), "Altered GNOME command or role accepted")
    direct = editor.replace(b"DBusActivatable=true\n", b"")
    require(not desktop_candidates({"org.example.Editor": direct.ljust(16385)}, programs),
            "Extended size allowance leaked to unrelated launchers")
    print("PASS GNOME desktop IDs and argument-free commands")


def check_more_launchers():
    samples = (
        ("Calendar", "gnome-calendar %U", 10992, True),
        ("Chess", "gnome-chess %U", 10329, True),
        ("Console", "kgx", 12541, True),
        ("GHex", "ghex %F", 8571, True),
        ("Loupe", "loupe %U", 8382, True),
        ("baobab", "baobab %U", 19073, True),
        ("clocks", "gnome-clocks", 23148, True),
        ("font-viewer", "gnome-font-viewer %u", 11064, True),
        ("Calculator", "gnome-calculator", 18241, False),
        ("FileRoller", "file-roller %U", 19751, False),
    )
    launchers = {}
    programs = {}
    for app, command, size, activated in samples:
        stem = "org.gnome." + app
        name = command.split()[0]
        programs[name] = False
        entry = f"[Desktop Entry]\nType=Application\nName={app}\nExec={command}\n".encode()
        if activated:
            entry += b"DBusActivatable=true\n"
            for changed in (entry.replace(b"Exec=", b"Exec=env "), entry.replace(b"Exec=", b"Exec=sh -c "),
                            entry.replace(b"\nDBus", b" --tab\nDBus"), entry + b"Terminal=true\n",
                            entry + b"NoDisplay=true\n", entry + b"Hidden=true\n", entry + b"NotShowIn=GNOME;\n"):
                require(not desktop_candidates({stem: changed}, (*programs, "env", "sh")),
                        "Altered D-Bus launcher reached the menu")
            require(not desktop_candidates({"org.example." + app: entry}, programs), "Unknown D-Bus desktop ID")
        launchers[stem] = (entry + b"[Desktop Action Tab]\nName=New\nExec=kgx --tab\n").ljust(size)
        limit = 32768 if size > 16384 else 16384
        require(not desktop_candidates({stem: entry.ljust(limit + 1)}, programs), "Exceeded desktop entry limit")
    require(desktop_candidates(launchers, programs) == programs and
            menu_commands(tuple(programs), extra=tuple(programs.items())) ==
            {name: b"exec /usr/bin/" + name.encode() for name in programs},
            "Installed applications must start without desktop action arguments")
    require(not desktop_candidates(launchers, ()) and
            not desktop_candidates(launchers | dict.fromkeys(programs, b""), programs),
            "Missing program or invalid same-name launcher reached the menu")
    print("PASS ten additional Arch desktop entries with argument-free commands and bounded reads")


def click(session, x, y):
    send_input(session.seat, ((3, x, y), (1, 272, 1), (1, 272, 0), (3, WIDTH - 3, HEIGHT // 2)))


def check_cursor(session, stream):
    for x, y, left, minimum, maximum in ((48, 16, 8, 175, 210), (WIDTH // 2, HEIGHT // 2, 1, 100, 125)):
        send_input(session.seat, ((3, x, y),))
        for _ in range(32):
            pixels = memoryview(next(stream)).cast("I")
            area = [pixels[row * WIDTH + col] for row in range(y - 1, y + 23)
                    for col in range(x - left, x - left + 24)]
            if minimum <= area.count(0xff112137) <= maximum and area.count(0xfffaffff) >= 50:
                break
        else:
            raise ValueError(f"Missing Niri cursor at {(x, y)}")
    print("PASS Niri pointed a hand at Apps and restored the arrow on the desktop", flush=True)


def open_menu(session, stream, count):
    click(session, 48, 16)
    for _ in range(32):
        frame = next(stream)
        rows = [b"".join(frame[4 * (y * WIDTH + 24):4 * (y * WIDTH + 240)]
                         for y in range(top + 6, top + 30)) for top in range(50, 50 + 36 * count, 36)]
        if rows[0].count(bytes.fromhex("f7a6cbff")) < 3500:
            continue
        if all(len(set(memoryview(row).cast("I"))) > 20 for row in rows) and (
                session.request("Layers") == {"Layers": [LAYER, MENU]}):
            return
    raise ValueError("Application list or selected row did not render")


def search_rows(session, stream, count, selected):
    for _ in range(36):
        frame = next(stream)
        for index in range(count):
            top = 120 + 40 * index
            start = 4 * (top * WIDTH + 218)
            background = 42 if index == selected else 29
            if not all(abs(value - background) <= 2 for value in frame[start:start + 3]):
                break
            text = b"".join(frame[4 * (y * WIDTH + 24):4 * (y * WIDTH + 210)]
                            for y in range(top - 10, top + 10))
            if len(set(memoryview(text).cast("I"))) < 15:
                break
        else:
            if count == 1:
                start = 4 * (160 * WIDTH + 218)
                if all(abs(value - 29) <= 2 for value in frame[start:start + 3]):
                    continue
            if session.request("Layers") == {"Layers": [LAYER, MENU]}:
                return
    raise ValueError("Pond search results or keyboard selection did not render")


def choose(session, index):
    click(session, 96, 68 + 36 * index)


def closed(session, stream):
    for _ in range(24):
        frame = next(stream)
        start = 4 * (WIDTH * 68 + 24)
        if frame[start:start + 864].count(bytes.fromhex("f7a6cbff")) < 50 and (
                session.request("Layers") == {"Layers": [LAYER]}):
            return
    raise ValueError("Applications overlay stayed open")


def exercise(session, stream, client):
    check_cursor(session, stream)
    client.settimeout(45)
    with client.makefile("rb") as requests:
        open_menu(session, stream, 5)
        send_input(session.seat, ((1, 1, 1), (1, 1, 0)))
        closed(session, stream)
        for index, expected in ((4, b"weston-simple-egl\n"), (2, b"nnn\n")):
            open_menu(session, stream, 5)
            choose(session, index)
            require(requests.readline(128) == expected, "Unexpected application request by mouse")
            closed(session, stream)
        open_menu(session, stream, 5)
        send_input(session.seat, ((1, 108, 1), (1, 108, 0), (1, 28, 1), (1, 28, 0)))
        require(requests.readline(128) == b"mg\n", "Unexpected application request by keyboard")
        closed(session, stream)
    print("PASS Pond app menu dismissed on Escape and selected three apps by mouse and keyboard", flush=True)
