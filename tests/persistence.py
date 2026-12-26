import contextlib
import fcntl
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from durability import check_filesystem, digest
from interactive import editor, exchange, exit_shell
from applications import fork_connection
from shared_root import CWD, call, read
from session import command_stream, command_terminal, root_env, session_owner, shared_root

PAYLOAD = b"saved by Arch Bash\n"
HOME = b"/home/linxnu"
NAME = HOME + b"/desktop-document\0"
CHECK_USER = b"""set -eu
test "$UID:$EUID:$USER:$HOME:$PWD" = 1100:1100:linxnu:/home/linxnu:/home/linxnu
if cd /root 2>/dev/null; then exit 26; fi
umask 077
"""
WRITE = CHECK_USER + b"""test ! -e desktop-document
echo 'saved by Arch Bash' > desktop-document
echo ephemeral > /tmp/desktop-note
echo saved
"""
VERIFY = CHECK_USER + b"""test ! -e /tmp/desktop-note
cat desktop-document
cat editor-note
if echo changed 2>/tmp/error > desktop-document; then exit 20; fi
echo verified
exit 0
"""


def blocked(command, work, image, action="write", gpt=False, account="linxnu"):
    with contextlib.ExitStack() as channels:
        fds = []
        for _ in range(3):
            client, server = socket.socketpair()
            channels.enter_context(client)
            fds.append(channels.enter_context(server).fileno())
        env = root_env(image)
        if action:
            env["LINXNU_DURABILITY"] = action
        else:
            env.pop("LINXNU_DURABILITY", None)
        if gpt:
            env["LINXNU_SAMPLE_GPT"] = "4096"
        owner = ["--user", account] if account else []
        result = subprocess.run([*command, "--root-service", *map(str, fds), *owner],
                                pass_fds=[image.fileno(), *fds], env=env, timeout=30,
                                input=b"", capture_output=True, cwd=work)
        expected = 64 if gpt or account != "linxnu" else 125
        if result.returncode != expected or result.stdout or b"PASS " in result.stderr:
            raise ValueError(f"Expected storage refusal {expected}, got {result.returncode}, "
                             f"stdout bytes={len(result.stdout)}, success marker={b'PASS ' in result.stderr}")


def guard(writer, reader, work, image, check):
    before = digest(check.fileno())
    blocked(writer, work, image)
    if before != digest(check.fileno()):
        raise ValueError("Rejected linked image was modified")
    os.unlink(image.name)
    blocked(writer, work, check)
    blocked(writer, work, image, None)
    blocked(writer, work, image, "verify")
    blocked(writer, work, image, gpt=True)
    blocked(writer, work, image, account=None)
    blocked(writer, work, image, account="root")
    blocked(writer, work, image, account="guest")
    blocked(reader, work, image)
    os.fchmod(image.fileno(), 0o640)
    blocked(writer, work, image)
    os.fchmod(image.fileno(), 0o600)
    fcntl.flock(check, fcntl.LOCK_EX | fcntl.LOCK_NB)
    blocked(writer, work, image)
    fcntl.flock(check, fcntl.LOCK_UN)
    if before != digest(check.fileno()):
        raise ValueError("An invalid request changed the filesystem")


def check_owner(peer, path, mode=None):
    metadata = call(peer, 79, CWD, 0x100, body=path)
    permissions, _, uid, gid = struct.unpack_from("<4I", metadata, 16)
    if (uid, gid) != (1100, 1101) or (mode is not None and permissions != mode):
        raise ValueError(f"Unexpected Linux owner or mode {uid}:{gid} {permissions:o}")


def check_mounts(peer, writing):
    for path, readonly in ((b"/", True), (b"/usr/bin", True), (b"/etc", True), (b"/tmp", False), (b"/home", True),
                           (HOME, not writing)):
        call(peer, 56, CWD, 0o40000, body=path + b"\0")
        flags, = struct.unpack_from("<Q", call(peer, 44), 80)
        call(peer, 57)
        if bool(flags & 1) != readonly:
            raise ValueError(f"Unexpected Linux mount mode at {path!r}")


def session(service, bash, work, image, writing, *, desktop_saved=False, split=False):
    with tempfile.TemporaryFile() as errors:
        try:
            with shared_root(service, image, work, errors, user="linxnu") as root:
                root.panel.settimeout(30)
                root.compositor.settimeout(30)
                if session_owner(root, "linxnu") != (1100, 1101):
                    raise ValueError("Unexpected Linux session owner")
                check_mounts(root.compositor, writing)
                check_owner(root.panel, HOME + b"\0", 0o40700)
                if split:
                    original = b"existing home document\n"
                    call(root.compositor, 56, CWD, 0, 0, HOME + b"/installed-note\0")
                    if call(root.compositor, 63, 0, 256, expected=len(original)) != original:
                        raise ValueError("Missing document on the installed home subvolume")
                    call(root.compositor, 57)
                if writing:
                    with fork_connection(root.shell) as link, command_terminal(
                            bash, root._replace(shell=link), work, errors) as (pty, process):
                        exchange(pty, b"")
                        exchange(pty, b"umask 077\r")
                        editor(pty, process, persistent=True)
                        exit_shell(pty, process)
                check_owner(root.panel, HOME + b"/editor-note\0", 0o100600)
                if desktop_saved:
                    check_owner(root.panel, HOME + b"/pond-note\0", 0o100600)
                with command_stream(bash, root, work, errors) as (terminal, shell):
                    terminal.settimeout(45)
                    if desktop_saved:
                        terminal.sendall(b"cat /home/linxnu/pond-note\n")
                        note = b"aurora desktop\n"
                        if read(terminal, len(note)) != note:
                            raise ValueError("Missing document saved in the graphical session")
                    terminal.sendall(WRITE if writing else VERIFY)
                    if writing:
                        answer = read(terminal, 6)
                        if answer != b"saved\n":
                            raise ValueError(f"Bash could not save the document: {answer + terminal.recv(512)!r}")
                        call(root.compositor, 56, CWD, 0, 0, NAME)
                        if call(root.compositor, 63, 0, 256, expected=len(PAYLOAD)) != PAYLOAD:
                            raise ValueError("Shared mount has stale file contents")
                        call(root.compositor, 57)
                        call(root.panel, 56, CWD, 0o2001, 0, NAME)
                        call(root.panel, 64, body=b"appended\n", expected=9)
                        call(root.panel, 82)
                        call(root.panel, 57)
                        terminal.sendall(b"cat desktop-document\nexit 0\n")
                    check_owner(root.panel, NAME, 0o100600)
                    expected = PAYLOAD + b"appended\n" + (b"" if writing else b"aurora\nlinux desktop\nverified\n")
                    output = read(terminal, len(expected))
                    if output != expected or shell.wait(timeout=45) or terminal.recv(1):
                        raise ValueError(f"Unexpected command output {output!r}")
        finally:
            errors.seek(0)
            log = errors.read(65536)
            sys.stderr.buffer.write(log[:8192])
    if writing:
        if not re.search(rb"PASS (ext4|btrfs) write, [1-9]\d* writes, [1-9]\d* syncs", log):
            raise ValueError("Missing synced filesystem writes")
    elif log.count(b" unmounted, ") != 1:
        raise ValueError("Missing clean read-only shutdown")


def save_desktop(work, image, writer, reader, compositor, panel, daemon):
    from foot import exercise
    with tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            exercise(work, image, frames, errors, compositor, panel, reader, daemon, writer=writer)
            log = os.pread(errors.fileno(), 1 << 20, 0)
            if not re.search(rb"PASS (ext4|btrfs) write, [1-9]\d* writes, [1-9]\d* syncs", log):
                raise ValueError("Missing desktop filesystem sync")
            if b"Exiting due to IPC request" not in log or b"ERROR quickshell.paths" in log:
                raise ValueError("The Linux panel did not complete the session cleanly")
        except Exception:
            sys.stderr.buffer.write(os.pread(errors.fileno(), 16384, 0))
            raise


def check_documents(kind, fd, graphical):
    if sys.platform != "linux":
        return
    expected = {"desktop-document": PAYLOAD + b"appended\n", "editor-note": b"aurora\nlinux desktop\n"}
    if graphical:
        expected["pond-note"] = b"aurora desktop\n"
    source = f"/proc/self/fd/{fd}"
    if kind == "ext4":
        for name, data in expected.items():
            command = ["debugfs", "-R", f"cat /home/linxnu/{name}", source]
            result = subprocess.run(command, pass_fds=(fd,), capture_output=True, check=True, timeout=30)
            if result.stdout != data:
                raise ValueError(f"debugfs could not verify {name}")
    else:
        with tempfile.TemporaryDirectory() as target:
            split = kind == "btrfs-split"
            if split:
                expected["installed-note"] = b"existing home document\n"
            names = "|".join(expected)
            pattern = ("^/(|home(|/linxnu(|/(" + names + "))))$" if split else
                       "^/(|@(|/home(|/linxnu(|/(" + names + ")))))$")
            subprocess.run(["btrfs", "restore", "--path-regex", pattern, source, target],
                           pass_fds=(fd,), check=True, timeout=60)
            home = Path(target, "" if split else "@", "home", "linxnu")
            if {path.name: path.read_bytes() for path in home.iterdir()} != expected:
                raise ValueError("btrfs restore could not verify saved documents")
    print(f"PASS Linux filesystem tools read {len(expected)} saved documents directly from {kind}", flush=True)


def test(kind, writer, reader, *desktop):
    source = Path("build/desktop-roots") / (kind + ".img")
    with tempfile.TemporaryDirectory() as folder, source.open("rb") as original:
        work = Path(folder) / "work"
        work.mkdir()
        initial = digest(original.fileno())
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as image, open(image.name, "rb") as check:
            shutil.copyfileobj(original, image)
            image.flush()
            os.fsync(image.fileno())
            guard(writer, reader, work, image, check)
            service = ["/usr/bin/env", "LINXNU_DURABILITY=write", *writer]
            session(service, reader, work, image, True, split=kind == "btrfs-split")
            if desktop:
                save_desktop(work, image, service, reader, *desktop)
            image.close()
            changed = digest(check.fileno())
            if initial == changed:
                raise ValueError("No change after a successful write")
            check_filesystem(kind.split("-")[0], check.fileno())
            check_documents(kind, check.fileno(), bool(desktop))
            session(reader, reader, work, check, False, desktop_saved=bool(desktop), split=kind == "btrfs-split")
            if digest(check.fileno()) != changed or os.listdir(work) or digest(original.fileno()) != initial:
                raise ValueError("Unexpected change to the fixture, host directory or read-only volume")
        print(f"PASS {kind} user documents, ownership and permissions verified after read-only remount", flush=True)


if __name__ == "__main__":
    graphical = sys.argv[1:2] == ["--desktop"]
    count = 5 if graphical else 2
    args = sys.argv[2 if graphical else 1:]
    if len(args) < count:
        raise SystemExit("Expected writer and reader with optional Niri, Quickshell and dbus-daemon")
    commands = [[*args[:-count], Path(binary).resolve()] for binary in args[-count:]]
    for variant in ("ext4", "btrfs-16", "btrfs-split"):
        test(variant, *commands)
