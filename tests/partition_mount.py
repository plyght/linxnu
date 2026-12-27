import contextlib
import json
import os
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

from attached import Rejected, attached, device_pair, diagnostic, require
from app_menu import click
from applications import fork_connection
from desktop_commands import KEYS, captures, dismiss, send_input, type_line
from durability import check_filesystem, digest
from editor_session import control
from foot import focused
from launcher import check_log, check_timing, close_window, wait_window
from launch import metal_buffers, mounted_workstation, running
from metal_desktop import check as check_transfers
from pond_settings import NOFOLLOW, Preferences, Unavailable, niri_config
from pond_sidebar import BASE
from pty_bridge import terminal_stream
from shared_root import CWD, HEADER, REPLY, call, read
from session import (client_env, command_stream, desktop, filesystem_request, media_handles, root_handles, root_service,
                     selection_bytes, session_owner, shared_root)
from volumes import digest as disk_digest, table

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from access import open_partition, received
from desktop_packages import PROFILE
from installed import reader
from media import (DesktopMismatch, MountError, MountRecord, PREPARED, RELEASED, WRITABLE_RELEASED, completed_mount,
                   installation, read_commands, writable_root, write_commands)
from storage import check_target, metadata, partition_id, records

BUILD = Path("build").resolve()
USER = "linxnu"
HOME = b"/home/linxnu"
DOCUMENT = HOME + b"/original\0"
POND_DOCUMENT = HOME + b"/pond.txt\0"
POND_TEXT = b"written in pond\n"
CLOCK = HOME + b"/.config/pond-interface/datetime.json\0"
THEME = HOME + b"/.config/pond-interface/theme.json\0"
COMMAND = 'umask 077; test "$(cat original)" = before && echo changed > original && echo ordinary > new-note'
FILES = {b"original": b"changed\n", b"new-note": b"ordinary\n"}
INSTALLED = ("bash", "cat", "foot", "mg", "weston-simple-egl")
BACKGROUND = b"Linux background syncfs complete\n"
NIRI = {
    b".config/niri/config.kdl\0": (b'workspace "Studio"\nworkspace "Inbox"\ninclude "./cfg/layout.kdl"\n'
                                  b'include "./cfg/keybinds.kdl"\n'),
    b".config/niri/cfg/layout.kdl\0": b'layout { gaps 14; }\nanimations { workspace-switch { off; }; }\n',
    b".config/niri/cfg/keybinds.kdl\0": (b'binds { Ctrl+F10 { focus-workspace "Inbox"; }; '
                                        b'Ctrl+F9 { focus-workspace "Studio"; }; }\n'),
}


def offline_mount_status():
    from media import check_space, preflight_failure, session_signals

    for blocks, files, free, reason in ((0, 32, 21, "no space"), (1, 32, 0, "no free inodes"),
                                        (1, 32, 1, ""), (1, 0, 0, "")):
        data = struct.pack("<32x3Q64x", blocks, files, free)
        try:
            check_space(data, "the home filesystem")
        except MountError as error:
            require(reason and reason in str(error), "Unexpected Linux free space rejection")
        else:
            require(not reason, "Full Linux filesystem passed the space check")
    print("PASS writable preflight checks user-available blocks and finite inode counts")

    summary = b"PASS btrfs unmounted, 15 writes, 3 syncs\n"
    with tempfile.TemporaryFile() as errors:
        for event, phrase in ((b"Attachment rejected at claim", "disk claim"),
                              (b"Attachment rejected at mounts", "unmounted"),
                              (b"Partition rejected at LUKS signature", "LUKS"),
                              (b"Partition flush unavailable before mount", "flush"),
                              (b"FAIL Aurora first boot pending", "first boot"),
                              (b"FAIL mount Linux root 0x1", "root and home"),
                              (b"Linux account or mount verification failed", "account"),
                              (b"Volume rejected or session failed", "ext4 or Btrfs")):
            errors.seek(0)
            errors.truncate()
            errors.write(b"private disk identity\n" + event + b"\nVolume rejected or session failed\n")
            errors.flush()
            reason = preflight_failure(errors)
            require(phrase in reason and "private" not in reason, "Unrecognized or unfiltered mount failure")
        valid = PREPARED + WRITABLE_RELEASED + summary
        for record in (PREPARED, PREPARED + WRITABLE_RELEASED, summary + PREPARED + WRITABLE_RELEASED,
                       valid[:-1], valid.replace(b"3 syncs", b"2 syncs"), valid + valid, valid):
            errors.seek(0)
            errors.truncate()
            errors.write(record)
            errors.flush()
            require(completed_mount(errors) == (record == valid), "Unexpected writable shutdown status")
    original = signal.getsignal(signal.SIGINT)
    with session_signals() as shutdown:
        try:
            signal.raise_signal(signal.SIGINT)
        except KeyboardInterrupt:
            pass
        else:
            raise Rejected("An active session ignored cancellation")
        signal.raise_signal(signal.SIGINT)
        shutdown()
        signal.raise_signal(signal.SIGTERM)
    require(signal.getsignal(signal.SIGINT) == original, "Signal handler remained after unmount")
    print("PASS mount diagnostics, cancellation, protected shutdown and release order")


def offline():
    offline_mount_status()
    require("LINXNU_MEDIA_ACCESS" not in client_env(), "Client inherited writable mode")
    options = ("--read-write", "--user", USER)
    for args in (("--inspect", *options), ("--check-desktop", *options), ("--desktop", "--read-write"),
                 ("--setup", *options), ("--setup", "--user", USER, "--window"), ("--setup",), ("--pond",),
                 ("--setup", "1", "--user", USER, "--require", "cat"), ("--pond", *options),
                 ("--setup", "1", "--user", USER, "--foot"), ("--pond", "--user", USER, "--archives", "."),
                 ("--setup", "--user", USER, "--terminal"), ("--inspect", "--terminal"),
                 ("--setup", "--user", USER, "--app", "lua"), ("--desktop", "--terminal-app", "lua"),
                 ("--setup", "3", "--user", USER, "--x11-app", "xeyes"),
                 ("--setup", "4", "--user", USER, "--x11-app", "xeyes", "--x11-app", "xclock"),
                 ("--setup", "--user", USER, "--x11-app", "xeyes", "--x11-app", "xeyes"),
                 ("--pond", "--user", USER, "--x11-app", "xeyes", "--app", "xeyes"),
                 ("--pond", "--user", USER, "--x11-app", "xeyes", "--terminal-app", "xeyes"),
                 ("--setup", "--user", USER, "--x11-app", "Xwayland"),
                 ("--pond", "--user", USER, "--x11-app", "xkbcomp"),
                 ("--setup", "--user", USER, "--x11-app", "bash"),
                 ("--setup", "--user", USER, "--x11-app", "nano"),
                 ("--setup", "--user", USER, "--x11-app", "../xeyes"),
                 ("--setup", "--user", USER, "--x11-app", "xeyes -v"),
                 ("--setup", "--user", USER, "--x11-app", "x" * 64),
                 ("--pond", "--user", USER, "--app", "lua", "--terminal-app", "lua"),
                 ("--pond", "--user", USER, "--terminal-app", "nano"), ("--pond", "--user", USER, "--app", "../app"),
                 ("--pond", "--user", USER, "--terminal-app", "bash"), ("--pond", "--user", USER, "--app", "x" * 64),
                 ("--pond", "--user", USER, "--terminal-app", "lua -v"), ("--pond", "--user", USER, "--app", "x;exit"),
                 ("--pond", "--user", USER, "--drag-in"), ("--inspect", "--drag-in"), ("--inspect", "--drag-out"),
                 ("--desktop", "--read-write", "--user", USER, "--drag-in"),
                 ("--setup", "--user", USER, "--drag-in"), ("--pond", "--user", USER, "--gtk-gl"),
                 ("--inspect", "--gtk-gl"), ("--prepare-commands", "2", "--gtk-gl"),
                 ("--pond", "--user", USER, "--gtk-cpu"), ("--inspect", "--gtk-cpu"),
                 ("--setup", "--user", USER, "--gtk-gl", "--gtk-cpu"),
                 ("--inspect", "--clipboard"), ("--check-desktop", "--clipboard"),
                 ("--setup", "--user", USER, "--clipboard"),
                 ("--check-desktop", "--terminal"), ("--pond", "--user", USER, "--terminal", "--foot"),
                 ("--inspect", "--kit", "local.zip"), ("--pond", "--user", USER, "--kit", "local.zip"),
                 ("--setup", "--user", USER, "--kit", "local.zip", "--archives", "."),
                 ("--setup", "--kit", "local.zip", *options),
                 ("--pond", "--user", "root"), ("--setup", "--user", USER, "--authorize-read"),
                 ("--desktop", "--read-write", "--user", "root"), ("--desktop", "--authorize-read", *options),
                 ("--desktop", *options), ("--prepare-commands", "4", *options), ("--inspect", "--selected"),
                 ("--prepare-commands", "0"), ("--prepare-commands", "257"), ("--prepare-commands", "4", "--selected"),
                 ("--prepare-commands", "1", "--require", "cat"), ("--prepare-commands", "4", "--require", "../cat"),
                 ("--prepare-commands", "4", "--require", "cat", "--require", "cat"),
                 ("--check-desktop", "--require", "cat"), ("--desktop", "--selected", "--app-egl")):
        result = subprocess.run([sys.executable, "-B", BUILD.parent / "loader/media.py", *args],
                                input=b"", capture_output=True, timeout=10)
        require(result.returncode == 2 and not result.stdout, "Invalid writable command was accepted")
    with tempfile.TemporaryDirectory() as folder:
        status = Path(folder) / "state" / "mounts"
        uid = uuid4()
        record = MountRecord(uid, status)
        record.start()
        try:
            MountRecord(uid, status)
        except MountError:
            pass
        else:
            raise Rejected("Another writable session or an interrupted mount was accepted")
        record.finish()
        require(not list(status.iterdir()), "Mount marker survived clean shutdown")
        child = """import os, sys
from pathlib import Path
from uuid import UUID
from media import MountRecord
MountRecord(UUID(sys.argv[1]), Path(sys.argv[2])).start()
os._exit(0)
"""
        subprocess.run([sys.executable, "-B", "-c", child, str(uid), status], cwd=BUILD.parent / "loader",
                       stdin=subprocess.DEVNULL, check=True, timeout=10)
        try:
            MountRecord(uid, status)
        except MountError:
            pass
        else:
            raise Rejected("Mount marker missing after abrupt launcher exit")
        require(record.path.stat().st_size == 0, "Unexpected mount marker data")
        record.path.unlink()
        redirect = Path(folder) / "alias"
        redirect.symlink_to(status, target_is_directory=True)
        uncertain = MountRecord(uid, redirect / "nested")
        try:
            uncertain.start()
        except MountError:
            require(uncertain.original is None and not uncertain.path.parent.exists(), "Created redirected mount status")
        else:
            raise Rejected("Mount approved with a redirected status directory")
        print("PASS synced mount marker, refused a redirected parent and blocked reuse after launcher exit")
        path = Path(folder) / "descriptor"
        path.touch(mode=0o600)
        info = path.lstat()
        for flags in (os.O_RDONLY, os.O_RDWR, os.O_RDWR | os.O_SYNC | os.O_APPEND, os.O_RDWR | os.O_SYNC):
            expected = flags == os.O_RDWR | os.O_SYNC
            sender, receiver = socket.socketpair()
            with sender, receiver, os.fdopen(os.open(path, flags), "rb", buffering=0) as source:
                socket.send_fds(sender, [b"x"], [source.fileno()])
                sender.shutdown(socket.SHUT_WR)
                try:
                    with received(receiver, info, writable=True) as fd:
                        require(expected and not os.get_inheritable(fd), "Unexpected write handoff")
                except ValueError:
                    require(not expected, "Synchronous writer was rejected")
    print("PASS writable mounts require an explicit foreground desktop, user and synchronous descriptor")


def owner(root):
    require(session_owner(root, USER) == (1100, 1101), "Wrong mounted account")


def statfs(root, writable):
    for name in (b"/", b"/usr", b"/home", HOME):
        call(root.shell, 56, CWD, 0o40000, body=name + b"\0")
        flags, = struct.unpack_from("<Q", call(root.shell, 44), 80)
        call(root.shell, 57)
        require(flags & 15 == (14 if writable else 15), "Unexpected mount flags")
    meta = call(root.shell, 79, CWD, 0x100, body=HOME + b"\0")
    require(struct.unpack_from("<4I", meta, 16)[::2] == (0o40700, 1100), "Home permissions changed")
    return meta[:32]


def documents(channel):
    for name, expected in FILES.items():
        path = HOME + b"/" + name + b"\0"
        call(channel, 56, CWD, 0, body=path)
        meta = call(channel, 80)
        mode, _, uid, gid = struct.unpack_from("<4I", meta, 16)
        require((mode, uid, gid) == (0o100600, 1100, 1101), "Unexpected file permissions")
        require(call(channel, 63, 0, 256, expected=len(expected)) == expected, "Wrong document contents")
        call(channel, 57)


def contents(root):
    owner(root)
    statfs(root, False)
    with fork_connection(root.shell) as peer:
        state = Preferences(peer, 1100, True)
        require(state.home_mode == "ro" and not state.writable, "Read-only home was advertised as writable")
    documents(root.shell)
    call(root.shell, 56, CWD, 1, body=DOCUMENT, expected=-30)
    call(root.shell, 56, CWD, 0, body=b"/tmp/volatile\0", expected=-2)


def terminal_readback(command, root, work, errors):
    with terminal_stream(command, root, work, errors) as (client, shell):
        client.settimeout(30)
        require(client.recv(4096), "Missing Bash prompt on the mounted home")
        client.sendall(b'test -t 0 && test "$PWD" = "$HOME" && test "$UID" = 1100 && test -z "$HISTFILE" && '
                       b'test "$(cat original)" = changed && test "$(cat new-note)" = ordinary && exit 21; exit 22\r')
        require(shell.wait(timeout=30) == 21, "Interactive Bash could not read the mounted home")
    print("PASS interactive Bash read both persisted documents on a private terminal", flush=True)


def prepare(image, source, command, work, errors):
    with source.open("rb") as original:
        shutil.copyfileobj(original, image)
    image.flush()
    with shared_root(command, image, work, errors, user=USER) as root:
        owner(root)
        call(root.shell, 56, CWD, 0o301, 0o600, DOCUMENT)
        call(root.shell, 64, body=b"staged\n", expected=7)
        call(root.shell, 57)


class Declined(Exception):
    pass


def decline(root):
    owner(root)
    statfs(root, False)
    call(root.shell, 56, CWD, 1, body=DOCUMENT, expected=-30)
    raise Declined


def refused(command, handles, work, *, stage=None):
    with tempfile.TemporaryFile() as errors:
        try:
            with root_service(command, handles, work, errors, user=USER, preflight=decline):
                raise Rejected("A refused preflight reached the writable mount")
        except Declined:
            require(stage is None, "Invalid selection reached preflight")
        except (OSError, ValueError):
            require(stage is not None, "Preflight could not reach the selected filesystem")
        log = os.pread(errors.fileno(), 65536, 0)
        if stage:
            require(b"Attachment rejected at " + stage + b"\n" in log, "Wrong device rejection stage")
        require(PREPARED not in log and WRITABLE_RELEASED not in log, "Writable preflight was approved")


def before_clients(root, report):
    owner(root)
    statfs(root, True)
    require(report.get("bash") and report.get("mg") and all(report.values()), "Commands failed preflight")
    call(root.shell, 56, CWD, 1, body=b"/etc/passwd\0", expected=-13)
    call(root.shell, 56, CWD, 0o301, 0o600, b"/tmp/volatile\0")
    call(root.shell, 57)


def file_sync(root):
    channel = root.shell
    call(channel, 56, CWD, 0o4000, body=DOCUMENT)
    channel.sendall(HEADER.pack(25, 0, 3, 0, 0, 0, 0))
    flags, count = REPLY.unpack(read(channel, REPLY.size))
    require(flags > 0 and flags & 0o4000 and count == 0, "Linux dropped the nonblocking flag on open")
    call(channel, 23, 0, expected=1)
    call(channel, 25, 1, 4, flags & ~0o4000)
    call(channel, 25, 0, 3, expected=flags & ~0o4000)
    call(channel, 25, 0, 4, 0o2000)
    call(channel, 25, 1, 3, expected=(flags & ~0o4000) | 0o2000)
    call(channel, 25, 1, 4, flags | 0o20000, expected=-22)
    call(channel, 25, 1, 4, flags)
    call(channel, 25, 0, 3, expected=flags)
    call(channel, 64, 0, body=b"denied", expected=-9)
    for operation in (82, 83, 267, 81):
        call(channel, operation)
    call(channel, 57, 1)
    call(channel, 57)
    call(channel, 267, expected=-9)


def setting_value(channel, path, data):
    call(channel, 56, CWD, NOFOLLOW, body=path)
    try:
        meta = call(channel, 80)
        mode, links, uid, gid = struct.unpack_from("<4I", meta, 16)
        require((mode, links, uid, gid) == (0o100600, 1, 1100, 1101), "Wrong Pond file owner or permissions")
        if struct.unpack_from("<Q", meta, 48)[0] != len(data):
            return False
        return call(channel, 63, 0, 128, expected=len(data)) == data
    finally:
        call(channel, 57)


def clock_value(channel, expected):
    return setting_value(channel, CLOCK, b'{"timeFormat":"' + expected + b'"}\n')


def theme_value(channel, expected):
    return setting_value(channel, THEME, b'{"theme": "' + expected + b'"}\n')


def refuse_theme(state, value=b"hazel"):
    try:
        state.update_theme(value)
    except Unavailable:
        return
    raise Rejected("Unexpected Pond theme update")


def prepare_theme(channel, peer):
    state = Preferences(peer, 1100, True)
    stale = Preferences(peer, 1100, True)
    require(state.theme == "daylight" and state.theme_original is None, "Unexpected initial Pond theme")
    state.update_theme(b"north")
    require(theme_value(channel, b"north"), "Missing installed Pond theme")
    refuse_theme(stale)
    refuse_theme(state, b"unknown")
    refuse_theme(Preferences(peer, 1100, False))
    stale = Preferences(peer, 1100, True)
    require(stale.theme == "north" and stale.clock == "24", "A fresh Pond client missed the current settings")
    call(channel, 56, CWD, 2, body=THEME)
    try:
        call(channel, 25, 0, 6, body=struct.pack("<hh4xqqi4x", 1, 0, 0, 0, 0))
        refuse_theme(state)
    finally:
        call(channel, 57)
    for client, failed in ((state, False), (stale, True)):
        parent, panel = socket.socketpair()
        with parent, panel, panel.makefile("rb") as replies:
            panel.sendall(b"theme daylight\n")
            panel.shutdown(socket.SHUT_WR)
            client.serve(parent)
            parent.shutdown(socket.SHUT_WR)
            initial, updated = map(json.loads, replies)
            require(initial["theme"] == "north" and updated["error"] == failed and
                    updated["theme"] == ("north" if failed else "daylight"), "Unexpected theme acknowledgement")
    backup = HOME + b"/theme-test\0"
    call(channel, 276, CWD, CWD, 1, body=THEME + backup)
    for number in (36, 37):
        call(channel, number, CWD, CWD, body=backup + THEME)
        refuse_theme(state)
        refuse_theme(Preferences(peer, 1100, True))
        call(channel, 35, CWD, body=THEME)
    for data in (b"{", b'{"theme":"north","theme":"hazel"}', b'{"theme":"north","keep":true}', b'{"theme":"no"}'):
        call(channel, 56, CWD, 0o301, 0o600, body=THEME)
        call(channel, 64, 0, body=data, expected=len(data))
        call(channel, 57)
        refuse_theme(Preferences(peer, 1100, True))
        require(setting_value(channel, THEME, data), "Malformed Pond theme changed")
        call(channel, 35, CWD, body=THEME)
    call(channel, 276, CWD, CWD, 1, body=backup + THEME)
    require(theme_value(channel, b"daylight") and clock_value(channel, b"24"), "A refused update changed Pond settings")
    print("PASS Pond theme persisted, read-only, locked, stale, linked and malformed settings refused", flush=True)


def prepare_layout(root):
    channel = root.shell
    require(niri_config(root, 1100) is None, "Missing Niri configuration should keep the session defaults")
    for name in (b".config/niri\0", b".config/niri/cfg\0"):
        call(channel, 34, CWD, 0o700, body=name)
    for path, data in NIRI.items():
        call(channel, 56, CWD, NOFOLLOW | 0o301, 0o600, body=path)
        call(channel, 64, body=data, expected=len(data))
        call(channel, 57)
    settings = niri_config(root, 1100)
    require(settings and b"gaps 14;" in settings and b"Ctrl+F9" in settings and b"include" not in settings,
            "Missing or unfiltered Pond layout")
    call(channel, 0x10004, body=settings, expected=-13)
    call(root.panel, 0x10004, body=settings, expected=-13)
    call(root.compositor, 0x10004, body=b"\0", expected=-22)
    return settings


def verify_layout(channel, session):
    path = b"/run/linxnu-niri.kdl\0"
    call(channel, 56, CWD, 1, body=path, expected=-13)
    call(channel, 56, CWD, NOFOLLOW, body=path)
    try:
        info = call(channel, 80)
        require(struct.unpack_from("<3I", info, 16) == (0o100444, 1, 0), "Unprotected session configuration")
        length, = struct.unpack_from("<Q", info, 48)
        require(b"gaps 14;" in call(channel, 63, 0, 16384, expected=length), "Missing custom Niri layout")
    finally:
        call(channel, 57)
    for key, name in ((68, "Inbox"), (67, "Studio")):
        send_input(session.seat, ((1, 29, 1), (1, key, 1), (1, key, 0), (1, 29, 0)))
        deadline = time.monotonic() + 12
        while not any(w["is_focused"] and w["name"] == name for w in session.request("Workspaces")["Workspaces"]):
            require(time.monotonic() < deadline, "Niri missed an installed workspace binding")
            time.sleep(0.02)
    print("PASS Pond loaded the Linux layout and changed named workspaces with the installed shortcuts", flush=True)


def layout_readback(channel):
    require(all(setting_value(channel, path, data) for path, data in NIRI.items()), "Installed Niri files changed")
    print("PASS original Niri settings unchanged on a read-only remount", flush=True)


def prepare_clock(root):
    with fork_connection(root.shell) as peer:
        state = Preferences(peer, 1100, True)
        require(state.home_mode == "rw" and state.writable, "Pond missed the writable Linux home")
        require(state.readable and state.original is None and state.clock == "12", "Unexpected initial Pond setting")
        state.update(b"12")
        require(clock_value(root.shell, b"12"), "Missing clock setting")
        current = Preferences(peer, 1100, True)
        state.update(b"24")
        require(clock_value(root.shell, b"24") and current.original[0] == state.original[0],
                "Pond did not update the existing Linux file")
        for stale in (current, Preferences(peer, 1100, False)):
            try:
                stale.update(b"12")
            except Unavailable:
                pass
            else:
                raise Rejected("Stale or read-only setting accepted")
        backup = HOME + b"/clock-test\0"
        call(root.shell, 276, CWD, CWD, 1, body=CLOCK + backup)
        for number in (36, 37):
            call(root.shell, number, CWD, CWD, body=backup + CLOCK)
            require(not Preferences(peer, 1100, True).readable, "Linked clock setting accepted during startup")
            try:
                state.update(b"12")
            except Unavailable:
                pass
            else:
                raise Rejected("Linked setting accepted during update")
            call(root.shell, 35, CWD, body=CLOCK)
        call(root.shell, 276, CWD, CWD, 1, body=backup + CLOCK)
        require(clock_value(root.shell, b"24"), "A rejected change reached the clock file")
        print("PASS clock changed in place, read-only, stale, symlink and hardlink changes refused", flush=True)
        prepare_theme(root.shell, peer)


@contextlib.contextmanager
def open_document(source, work, errors, report, record, *, terminate=False, **options):
    with contextlib.ExitStack() as stack:
        mounted = []
        mount = writable_root(source, work, errors, USER, report, record,
                              on_mounted=mounted.append if terminate else None, **options)
        root = stack.enter_context(mount)
        with fork_connection(root.shell) as peer:
            peer.settimeout(10)
            call(peer, 56, CWD, 2, body=DOCUMENT)
            require(call(peer, 67, 0, 256, expected=7) == b"staged\n", "Wrong original file")
            require(BACKGROUND not in os.pread(errors.fileno(), 1 << 20, 0), "Unexpected flush before editing")
            call(peer, 68, 0, body=b"before\n", expected=7)
            deadline = time.monotonic() + 15
            while BACKGROUND not in os.pread(errors.fileno(), 1 << 20, 0):
                require(time.monotonic() < deadline, "Linux did not flush the edited file while idle")
                time.sleep(0.05)
            yield root
            expected = FILES[b"original"]
            require(call(peer, 67, 0, 256, expected=len(expected)) == expected,
                    "The open file did not reflect Bash edits")
            if terminate:
                process, = mounted
                require("--mount-session" in process.args and process.poll() is None and
                        os.getsid(process.pid) == process.pid, "Expected the live private mount service")
                process.terminate()
                require(peer.recv(1) == b"", "SIGTERM did not disconnect the open document before launcher cleanup")
                require(process.wait(timeout=30) == 0, "SIGTERM interrupted filesystem shutdown")
                print("PASS filesystem service handled SIGTERM with the launcher and file client still open", flush=True)
            guard = threading.Timer(20, peer.close)
            guard.daemon = True
            guard.start()
            try:
                stack.close()
            finally:
                guard.cancel()
                guard.join()
            require(peer.fileno() >= 0 and peer.recv(1) == b"", "Open Linux client held the mount after shutdown")
            require(os.pread(errors.fileno(), 1 << 20, 0).count(BACKGROUND) == 1, "Unexpected writeback report count")
            print("PASS idle writeback and clean shutdown with another client holding the edited file open", flush=True)


def lose_worker(image, work, errors, uid, directory, **options):
    record = MountRecord(uid, directory)
    children = []
    info = os.fstat(image.fileno())
    require(sys.platform == "linux" and stat.S_ISREG(info.st_mode) and not info.st_nlink and image.writable(),
            "Expected an unlinked Linux test image")
    start = os.fstat(errors.fileno()).st_size
    try:
        with writable_root(root_handles(image), work, errors, USER, {}, record, on_mounted=children.append,
                           **options) as root:
            data = b"sync completed\n"
            call(root.shell, 56, CWD, 0o301, 0o600, b"synced-note\0")
            call(root.shell, 64, 0, body=data, expected=len(data))
            call(root.shell, 82)
            call(root.shell, 267)
            process, = children
            require("--mount-session" in process.args and process.poll() is None and
                    os.getsid(process.pid) == process.pid and record.path.is_file(), "Unexpected mount service")
            process.kill()
            require(process.wait(timeout=20) == -signal.SIGKILL and root.shell.recv(1) == b"",
                    "Forced worker loss did not disconnect the Linux client")
    except ValueError:
        require(len(children) == 1 and children[0].returncode == -signal.SIGKILL, "Unexpected filesystem error")
    else:
        raise Rejected("Reported a clean close after forced worker loss")
    log = os.pread(errors.fileno(), 1 << 20, start)
    require(log.count(PREPARED) == 1 and b" writes, " not in log, "Unexpected clean release after worker loss")
    try:
        MountRecord(uid, directory)
    except MountError:
        print("PASS new writable session refused after SIGKILL during mounted Btrfs", flush=True)
        return data
    raise Rejected("A new writer could reuse an interrupted mount")


def verify_home(kind, fd):
    name = "@home" if kind == "btrfs-at" else "home"
    pattern = "^/(|" + name + "(|/linxnu(|/(original|new-note|installed-note))))$"
    with tempfile.TemporaryDirectory() as folder:
        subprocess.run(["btrfs", "restore", "--path-regex", pattern, f"/proc/self/fd/{fd}", folder],
                       pass_fds=(fd,), check=True, timeout=60)
        home = Path(folder, name, USER)
        expected = {**FILES, b"installed-note": b"existing home document\n"}
        require({os.fsencode(f.name): f.read_bytes() for f in home.iterdir()} == expected,
                f"Independent read of {name} did not find the edited and original files")
    print(f"PASS btrfs restore verified the existing document and both Bash edits in {name}", flush=True)


def pending_setup(command, source, work):
    with tempfile.TemporaryFile() as image, source.open("rb") as original, tempfile.TemporaryFile() as errors:
        shutil.copyfileobj(original, image)
        image.flush()
        fd = image.fileno()
        require(os.fstat(fd).st_nlink == 0, "Expected an unlinked test image")
        target = "/var/lib/aurora/firstboot"
        script = [f"mkdir {path}" for path in ("/var", "/var/lib", "/var/lib/aurora", target)]
        script.append(f"write /dev/null {target}/pending")
        subprocess.run(["debugfs", "-w", "-f", "-", f"/proc/self/fd/{fd}"], pass_fds=(fd,), check=True,
                       input=("\n".join(script) + "\n").encode(), capture_output=True, timeout=30)
        before = digest(fd)
        try:
            with root_service(command, root_handles(image), work, errors, user=USER, preflight=decline):
                raise Rejected("Writable mount during first boot")
        except (OSError, ValueError):
            log = os.pread(errors.fileno(), 65536, 0)
            require(b"FAIL Aurora first boot pending\n" in log and PREPARED not in log and digest(fd) == before,
                    "Missing first boot refusal or modified filesystem")
    print("PASS incomplete Aurora first boot blocked while the partition was still read-only", flush=True)


def linux(kind, prefix, source):
    def binary(name, write=False):
        wrapper = ["/usr/bin/env", "LINXNU_DURABILITY=write"] if write else []
        return [*wrapper, *prefix, BUILD / name]

    first = disk_digest(source)
    command = binary("ref-mounted-rw", True)
    with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryFile() as image, tempfile.TemporaryFile() as errors:
        work = Path(folder) / "work"
        work.mkdir()
        uid = uuid4()
        record = MountRecord(uid, Path(folder) / "status")
        if kind == "ext4":
            pending_setup(command, source, work)
        prepare(image, source, binary("ref-persistence-test", True), work, errors)
        before = digest(image.fileno())
        refused(command, root_handles(image), work)
        if kind == "ext4":
            with tempfile.TemporaryFile() as trace:
                try:
                    with writable_root(root_handles(image), work, trace, USER, {}, record, service=command,
                                       x11=("xeyes",)):
                        raise Rejected("Missing Xwayland reached the writable mount")
                except DesktopMismatch as error:
                    require("Xwayland" in str(error) and not record.original and
                            PREPARED not in os.pread(trace.fileno(), 65536, 0), "Unexpected X11 preflight failure")
        require(digest(image.fileno()) == before, "Rejected mount changed a Linux block")
        report = {}
        try:
            with open_document(root_handles(image), work, errors, report, record, terminate=kind == "btrfs-split",
                               foot=True, service=command, compositor=binary("root-winit"),
                               panel=binary("root-qs")) as root:
                before_clients(root, report)
                file_sync(root)
                prepare_clock(root)
                if kind == "ext4":
                    settings = prepare_layout(root)
                    with tempfile.TemporaryFile() as frames, desktop(
                            binary("root-winit"), work, None, frames, errors, root=root, layout=settings) as (session, niri):
                        stream = captures(frames, niri)
                        dismiss(session, stream, next(stream))
                        verify_layout(root.shell, session)
                with command_stream(binary("ref-desktop-root"), root, work, errors) as (terminal, shell):
                    terminal.settimeout(45)
                    terminal.sendall((COMMAND + " && cat original new-note && exit 0; exit 1\n").encode("ascii"))
                    data = b"".join(FILES.values())
                    require(read(terminal, len(data)) == data and shell.wait(timeout=30) == 0,
                            "Bash could not modify the installed files")
            log = os.pread(errors.fileno(), 1 << 20, 0)
            require(log.count(PREPARED) == 1 and log.count(b" writes, ") == 2, "Missing verified write cycle")
            record.finish()
            after = digest(image.fileno())
            require(before != after, "Linux did not update the selected filesystem")
            kind_name = kind.split("-")[0]
            check_filesystem(kind_name, image.fileno())
            if kind in ("btrfs-split", "btrfs-at"):
                verify_home(kind, image.fileno())
            if kind == "btrfs-split":
                synced = lose_worker(image, work, errors, uid, record.path.parent, foot=True, service=command,
                                     compositor=binary("root-winit"), panel=binary("root-qs"))
                after = digest(image.fileno())
                check_filesystem(kind_name, image.fileno())
            with os.fdopen(os.open(f"/proc/self/fd/{image.fileno()}", os.O_RDONLY), "rb") as check:
                image.close()
                with shared_root(binary("ref-session-root"), check, work, errors, user=USER) as root:
                    contents(root)
                    require(clock_value(root.shell, b"24"), "Linux clock setting did not persist")
                    require(theme_value(root.shell, b"daylight"), "Linux theme did not persist")
                    if kind == "ext4":
                        layout_readback(root.shell)
                    if kind == "btrfs-split":
                        call(root.shell, 56, CWD, 0, body=b"synced-note\0")
                        require(call(root.shell, 63, 0, 256, expected=len(synced)) == synced, "Lost synced document")
                        call(root.shell, 57)
                        print("PASS offline checksum check and synced document after Btrfs worker loss", flush=True)
                        terminal_readback(binary("ref-desktop-root"), root, work, errors)
                require(not os.listdir(work) and digest(check.fileno()) == after and disk_digest(source) == first,
                        "A read-only remount or the original fixture changed")
        except Exception:
            sys.stderr.buffer.write(os.pread(errors.fileno(), 8192, 0))
            raise
    print(f"PASS {kind}, cancelled mount unchanged, Bash edited existing and new files on the same filesystem", flush=True)


@contextlib.contextmanager
def device_handles(selection):
    node = os.lstat("/dev/" + selection[2])
    with open_partition(selection, node, False, writable=True) as fd, media_handles(
            fd, selection, writable=True) as handles:
        yield handles


def boundary(path):
    with path.open("rb") as disk:
        return os.pread(disk.fileno(), 2 << 20, 0), os.pread(disk.fileno(), 1 << 20, path.stat().st_size - (1 << 20))


def target(uid, length, sector, parent, partition):
    kind = "ARM64 root" if sector == 4096 and length == 256 << 20 else "data"
    return uid, Path(parent).name, Path(partition).name, length + (3 << 20), sector, 2 << 20, length, kind


def check_selection(selection):
    uid, parent, name, size, sector, start, length, kind = selection
    disks = records(metadata("list", "-plist", parent), "AllDisksAndPartitions")
    require(len(disks) == 1 and disks[0]["DeviceIdentifier"] == parent and disks[0]["Size"] == size,
            "Unexpected diskutil parent")
    row, = (p for p in records(disks[0], "Partitions") if p["DeviceIdentifier"] == name)
    info = metadata("info", "-plist", name)
    checks = {"WholeDisk": False, "DeviceIdentifier": name, "DeviceBlockSize": sector, "ParentWholeDisk": parent,
              "PartitionMapPartition": True, "PartitionMapPartitionOffset": start, "Size": length}
    failed = [key for key, expected in checks.items() if info.get(key) != expected]
    require(not failed, "Unexpected diskutil fields " + ", ".join(failed))
    require(partition_id(info["DiskUUID"]) == uid and check_target(row, info) == kind,
            "Unexpected diskutil identity or type")


def access(sector):
    require(sys.platform == "darwin" and os.getuid() == os.geteuid() != 0, "Use a regular Mac runner")
    with tempfile.TemporaryDirectory() as folder:
        directory = Path(folder).resolve()
        child, image = directory / "stamp", directory / "test.img"
        uid = uuid4()
        length = 256 << 20
        with child.open("xb") as contents:
            contents.write(b"LINXNU-DA-TEST".ljust(16, b"\0") + uid.bytes_le)
            contents.truncate(length)
        table(child, image, sector, selected=uid.bytes_le)
        image.chmod(0o600)
        before = disk_digest(image)
        with device_pair(image, writable=True, sector=sector) as nodes:
            selection = target(uid, length, sector, *nodes)
            with open_partition(selection, os.lstat(nodes[1]), False, writable=True) as fd:
                result = subprocess.run([BUILD / "media-access", str(fd)], pass_fds=(fd,),
                                        input=selection_bytes(selection), timeout=30)
                require(result.returncode == 0, f"Device access failed at stage {result.returncode}")
            check_selection(selection)
        require(disk_digest(image) == before, "Claim or cache flush changed the test device")
        print(f"PASS {sector}-byte sectors, verified writable child, claim, cache flush and release", flush=True)


def prepare_device():
    require(sys.platform == "darwin" and os.getuid() == os.geteuid() != 0, "Use a regular Mac runner")
    source = BUILD / "desktop-roots/btrfs-split.img"
    with tempfile.TemporaryDirectory() as folder:
        image = Path(folder).resolve() / "test.img"
        uid = uuid4()
        table(source, image, 4096, selected=uid.bytes_le, data_partition=True)
        image.chmod(0o400)
        before = disk_digest(image)
        with attached(image, sector=4096) as (parent, partition, fd):
            selection = target(uid, source.stat().st_size, 4096, parent, partition)
            shell = read_commands(BUILD / "fixture-inspect", fd, selection, 2, ("cat",))
            command_source = reader([BUILD / "fixture-inspect"], media_handles(fd, selection), RELEASED)
            profile, _, commands, components = installation(command_source, len(INSTALLED), INSTALLED)
            require(components is None, "Unexpected installed Pond shell on a bare fixture")
            require(profile == PROFILE and commands.files.released, "Wrong automatic profile or reader still open")
        require(shell.names == ("bash", "cat") and not shell.egl, "Wrong plain shell selection")
        require(commands.names == INSTALLED and commands.egl and disk_digest(image) == before,
                "Incomplete selection or modified partition")
    write_commands(shell, "fixture-shell")
    write_commands(commands, "fixture-selected")
    print(f"PASS detected {profile} and prepared Bash, cat, Foot, Mg and a graphics app from Btrfs")


def edit_in_pond(state, original, observer):
    session, _, _, panel, shell = state
    type_line(session.seat, COMMAND + " && weston-simple-egl", interval=0.01)
    app = focused(session, panel, shell, "org.freedesktop.weston.simple-egl", 2)
    documents(observer)
    print("PASS a second Linux client sees both files while the graphics app is running", flush=True)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        require(running(*state) and session.request("Layers") == {"Layers": BASE},
                "Pond or the desktop stopped during animation")
    session.request({"Action": {"CloseWindow": {"id": app["id"]}}})
    require(focused(session, panel, shell, "org.quickshell", 1)["id"] == original["id"], "Bash window changed")
    scale = session.request("Outputs")["Outputs"]["winit"]["logical"]["scale"]
    require(scale in (1, 2), "Unexpected display scale")
    click(session, int(126 * scale), int(305 * scale))
    deadline = time.monotonic() + 10
    while not clock_value(observer, b"12"):
        require(time.monotonic() < deadline and running(*state), "Pond switch did not change the Linux setting")
    print("PASS a live Linux process read the new clock format after a Pond click", flush=True)
    call(observer, 79, CWD, 0x100, body=POND_DOCUMENT, expected=-2)
    send_input(session.seat, ((1, 56, 1), (1, KEYS["e"], 1), (1, KEYS["e"], 0), (1, 56, 0)))
    window = focused(session, panel, shell, "org.quickshell", 2)
    require(window["title"] == "Files", "Pond did not open the Linux home")
    time.sleep(0.5)
    control(session.seat, "n")
    type_line(session.seat, "pond.txt", interval=0.04)
    type_line(session.seat, POND_TEXT.decode().rstrip(), interval=0.04)
    control(session.seat, "s")
    deadline = time.monotonic() + 15
    while True:
        status, _ = filesystem_request(observer, 79, CWD, 0x100, body=POND_DOCUMENT, limit=128)
        if status == 0:
            break
        require(status == -2 and time.monotonic() < deadline and running(*state), "Pond document did not appear")
        time.sleep(0.05)
    require(setting_value(observer, POND_DOCUMENT, POND_TEXT), "Wrong document from Pond")
    print("PASS a live Linux process read the new document from Pond Files", flush=True)
    close_window(state)
    print("PASS AppKit requested shutdown with Bash and Pond still open", flush=True)


def device(kind, *, selected=False):
    require(sys.platform == "darwin" and os.getuid() == os.geteuid() != 0, "Use a regular Mac runner")
    source = BUILD / "desktop-roots" / (kind + ".img")
    first = disk_digest(source)
    prefix = "fixture-selected" if selected else "fixture"
    writer = [BUILD / (prefix + "-rw")]
    with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryFile() as errors:
        directory = Path(folder).resolve()
        work = directory / "work"
        work.mkdir()
        image = directory / "test.img"
        child = directory / "linux.img"
        uid = uuid4()
        record = MountRecord(uid, directory / "status")
        bootstrap = ["/usr/bin/env", "LINXNU_DURABILITY=write", BUILD / "persistence-test"]
        with tempfile.TemporaryFile(dir=directory) as disk:
            prepare(disk, source, bootstrap, work, errors)
            disk.seek(0)
            with child.open("xb") as out:
                shutil.copyfileobj(disk, out)
        sector = 4096 if kind == "btrfs-split" else 512
        table(child, image, sector, selected=uid.bytes_le, data_partition=True)
        child.unlink()
        image.chmod(0o600)
        before = disk_digest(image)
        edges = boundary(image)
        length = source.stat().st_size

        with device_pair(image, writable=True, sector=sector) as nodes:
            selection = target(uid, length, sector, *nodes)
            internal = "fixture-selected-internal" if selected else "media-rw"
            refused([BUILD / internal], device_handles(selection), work, stage=b"internal media")
            refused(writer, device_handles((uuid4(), *selection[1:])), work, stage=b"metadata")
            refused(writer, device_handles(selection), work)
        require(disk_digest(image) == before, "Rejected device mount changed a block")
        print(f"PASS {kind} virtual device refused by internal build, wrong identity and cancellation wrote zero blocks",
              flush=True)
        fullscreen = kind == "btrfs-split"
        with device_pair(image, writable=True, sector=sector) as nodes:
            selection = target(uid, length, sector, *nodes)
            report = {}
            try:
                with open_document(device_handles(selection), work, errors, report, record,
                                   terminate=kind == "btrfs-split" and not selected, egl=selected, service=writer) as root:
                    before_clients(root, report)
                    file_sync(root)
                    if selected:
                        require(set(report) == set(INSTALLED), "Wrong command selection")
                        prepare_clock(root)
                        prepare_layout(root)
                    refused(writer, device_handles(selection), work, stage=b"claim")
                    peer = fork_connection(root.shell) if selected else contextlib.nullcontext()
                    with peer as observer, mounted_workstation(
                            root, work, fullscreen, errors, verify_drawable=True, egl=selected, sidebar=selected,
                            runner="fixture-selected-desktop" if selected else "desktop-root", writable=True,
                            show_apps=True, verified=report, identity=session_owner(root, USER), drag_in=selected) as state:
                        original = wait_window(state, errors, fullscreen)
                        if selected:
                            verify_layout(observer, state[0])
                            edit_in_pond(state, original, observer)
                        else:
                            type_line(state[0].seat, COMMAND + " && exit 21; exit 22")
                            require(state[4].wait(timeout=30) == 21, "Desktop Bash failed to write the documents")
                require(completed_mount(errors), "Missing device flush, close or claim release")
                record.finish()
            except Exception:
                log = os.pread(errors.fileno(), 1 << 20, 0)
                for event in (b"Attachment rejected", b"Partition flush unavailable", PREPARED.rstrip(),
                              b"Volume rejected", b"files on read-write", b"FAIL mount Linux", b"FAIL shell",
                              b"AppKit entered", b"Metal drawable verified", WRITABLE_RELEASED.rstrip()):
                    if event in log:
                        print("Device stage", event.decode("ascii"), file=sys.stderr)
                raise
            desktop_log = os.pread(errors.fileno(), 1 << 20, 0)
            require(desktop_log.count(b"files on read-write Linux root") == 2 and
                    desktop_log.count(b"files on read-only Linux root") == 2, "Missing mount transition")
        after = disk_digest(image)
        require(before != after and edges == boundary(image), "Wrong disk regions changed")
        image.chmod(0o400)
        with attached(image, sector=sector) as (parent, partition, fd), tempfile.TemporaryFile() as log:
            selection = target(uid, length, sector, parent, partition)
            with root_service([BUILD / (prefix + "-root")], media_handles(fd, selection), work, log, user=USER) as root:
                contents(root)
                if selected:
                    require(clock_value(root.shell, b"12"), "Pond setting did not survive reattachment")
                    require(theme_value(root.shell, b"daylight"), "Pond theme did not survive reattachment")
                    require(setting_value(root.shell, POND_DOCUMENT, POND_TEXT),
                            "Pond document did not survive reattachment")
                    layout_readback(root.shell)
                    print("PASS reattached Linux home contains Pond's document with its owner and mode", flush=True)
                    terminal_readback([BUILD / "fixture-shell-desktop"], root, work, log)
            require(os.pread(log.fileno(), 65536, 0).count(RELEASED) == 1, "Failed to release fresh reader")
        require(after == disk_digest(image) and not os.listdir(work) and first == disk_digest(source),
                "Readback changed the device or the original fixture")
        print(f"PASS {kind} desktop changed an existing file and created a new file on the GPT child, "
              "detached, reattached and verified both. GPT and adjacent partition unchanged.", flush=True)
        check_log(desktop_log, fullscreen, kind)
        if selected:
            print("PASS reattached Linux home contains the clock setting selected in Pond", flush=True)
            check_timing(desktop_log)
            check_transfers(desktop_log, True, wallpaper=True, files=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--offline"]:
        offline()
    elif sys.argv[1:2] == ["--linux"] and sys.platform == "linux":
        for kind in ("ext4", "btrfs-16", "btrfs-split", "btrfs-at"):
            linux(kind, sys.argv[2:], BUILD / "desktop-roots" / (kind + ".img"))
    elif sys.argv[1:] in (["--access"], ["--devices"], ["--prepare-device"], ["--selected-device"]):
        try:
            if sys.argv[1] == "--access":
                for size in (512, 4096):
                    access(size)
            elif sys.argv[1] == "--prepare-device":
                prepare_device()
            elif sys.argv[1] == "--selected-device":
                os.environ["LINXNU_PACING"] = "1"
                with metal_buffers(True, selected=True, partition=True, runner="fixture-shell-desktop"):
                    result = subprocess.check_output([BUILD / "fixture-shell-desktop", "--list-commands"], timeout=10)
                    require(result.splitlines() == [b"/usr/bin/bash", b"/usr/bin/cat"], "Wrong shell bundle")
                print("PASS Metal desktop available with Bash and cat alone", flush=True)
                with metal_buffers(True, runner="fixture-selected-desktop"):
                    device("btrfs-split", selected=True)
                print("PASS fullscreen Pond on Metal used the commands prepared from a Linux partition")
            else:
                for kind in ("ext4", "btrfs-split"):
                    device(kind)
        except Rejected as error:
            sys.exit(str(error))
        except Exception as error:
            sys.exit("Writable attachment failed " + diagnostic(error))
    else:
        raise SystemExit("Expected --offline, --linux [runner], --access, --devices, --prepare-device or --selected-device")
