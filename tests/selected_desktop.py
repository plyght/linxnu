import os
import subprocess
import sys
import tempfile
from pathlib import Path

from desktop_apps import run as run_menu
from desktop_commands import type_line
from applications import TERMINAL, available, discovered_menu, menu_commands
from egl_commands import run as run_graphics
from launch import BUILD, running, workstation
from launcher import check_log, wait_window
from niri_root import session
from session import root_image, shared_root
from volumes import digest
from winit import require


def fullscreen(path):
    before = digest(path)
    with tempfile.TemporaryFile() as errors:
        try:
            with workstation("btrfs-16", True, errors, verify_drawable=True, selected=True, user="linxnu") as state:
                wait_window(state, errors, True)
                type_line(state[0].seat, 'test "$UID:$PWD" = 1100:/home/linxnu && test $(seq 22 22) -eq 22 '
                          '&& exit 21; exit 22')
                require(state[4].wait(timeout=35) == 21 and not running(*state),
                        "Selected command did not run from the fullscreen terminal")
        finally:
            log = os.pread(errors.fileno(), 1 << 20, 0)
            sys.stderr.buffer.write(log[:16384])
    require(digest(path) == before and log.count(b" unmounted, ") == 1, "Unclean selected desktop shutdown")
    check_log(log, True, "btrfs-16")


def script_menu(path, command, cwd):
    from partition_reader import check_commands

    extra = (("bashbug", True),)
    with tempfile.TemporaryFile() as errors, root_image(path) as image, shared_root(
            command, image, cwd, errors, user="linxnu") as root:
        verified = check_commands(root)
        require(verified.get("bashbug"), "The mounted Bash script failed verification")
        names = available(command, verified, extra=extra)
        listed, selected, _, x11 = discovered_menu(root.shell, command, verified, extra=extra)
        require("bashbug" in names and "bashbug" in listed and "bashbug" not in x11 and
                menu_commands(listed, extra=selected, x11=x11)["bashbug"] == TERMINAL + b"/usr/bin/bashbug",
                "The measured script did not reach the Foot launcher")
        try:
            available(command, verified | {"bashbug": False}, extra=extra)
        except ValueError as error:
            require("Could not verify bashbug" in str(error), "Incorrect script verification failure")
        else:
            raise ValueError("An unverified script appeared in Apps")
    print("PASS verified installed Bash script in the selected and discovered terminal menus")


def run(args, build=BUILD):
    pond = args[:1] == ["--pond"]
    args = args[int(pond):]
    runner = build / ("selected-desktop" if sys.platform == "darwin" else "ref-selected-desktop")
    log = runner.with_suffix(".log").read_text().splitlines()
    commands = [line.split()[1] for line in log if line.startswith("Selected ") and len(line.split()) == 2]
    expected_commands = ("bash bashbug cat dbus-send env foot gdbus mg mkdir niri seq sort wayland-info wc "
                         "weston-simple-egl weston-simple-shm")
    require(commands == expected_commands.split()
            and "Selected graphics EGL" in log and "Excluded lua (command limit reached)" in log
            and "Excluded python3.14 (command limit reached)" in log, "Unexpected desktop command selection")
    linked = subprocess.check_output([*args, runner, "--list-commands"], text=True, timeout=20)
    require(sorted(linked.splitlines()) == ["/usr/bin/" + name for name in commands],
            "The linked desktop command list differs from the selection")
    script = b"set -eu -o pipefail\nseq 1 31 | sort -rn | wc -l\nniri --version\nbashbug --version\n"
    expected = b"31\nniri 26.04 (v26.04-modified)\nGNU bashbug, version 5.3.20-release\n"
    with tempfile.TemporaryDirectory() as folder:
        for kind in ("ext4", "btrfs-16"):
            path = build / "desktop-roots" / (kind + ".img")
            size = path.stat().st_size
            session([*args, runner], Path(folder), path, script, expected, 0, size)
            session([*args, runner], Path(folder), path, b"/usr/bin/lua -v\n", b"", 126, size)
            if kind == "ext4":
                script_menu(path, [*args, runner], Path(folder))
            print(f"PASS selected desktop on {kind}, Bash pipeline, Niri version and excluded Lua refused")
    if sys.platform == "darwin":
        fullscreen(path)
    programs = [*args, build / "root-winit", build / "root-qs", runner, build / "dbus-daemon"]
    if pond:
        run_menu(build / "desktop-roots" / "ext4.img", *programs)
    run_graphics(path, *programs)


if __name__ == "__main__":
    run(sys.argv[1:])
