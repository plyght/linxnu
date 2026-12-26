import contextlib
import fcntl
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from durability import check_filesystem, digest
from interactive import editor, exchange, exit_shell
from applications import fork_connection
from shared_root import CWD, call, read
from session import command_stream, command_terminal, root_env, shared_root

PAYLOAD = b"saved by Arch Bash\n"
NAME = b"/root/desktop-document\0"
WRITE = b"""set -eu
test ! -e /root/desktop-document
echo 'saved by Arch Bash' > /root/desktop-document
echo ephemeral > /tmp/desktop-note
echo saved
"""
VERIFY = b"""set -eu
test ! -e /tmp/desktop-note
cat /root/desktop-document
cat /root/editor-note
if echo changed 2>/tmp/error > /root/desktop-document; then exit 20; fi
echo verified
exit 0
"""


def blocked(command, work, image, action="write", gpt=False):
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
        result = subprocess.run([*command, "--root-service", *map(str, fds)],
                                pass_fds=[image.fileno(), *fds], env=env, timeout=30,
                                input=b"", capture_output=True, cwd=work)
        if result.returncode != 125 or result.stdout or b"PASS " in result.stderr:
            raise ValueError(f"Expected storage refusal 125, got {result.returncode}, "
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
    blocked(reader, work, image)
    os.fchmod(image.fileno(), 0o640)
    blocked(writer, work, image)
    os.fchmod(image.fileno(), 0o600)
    fcntl.flock(check, fcntl.LOCK_EX | fcntl.LOCK_NB)
    blocked(writer, work, image)
    fcntl.flock(check, fcntl.LOCK_UN)
    if before != digest(check.fileno()):
        raise ValueError("An invalid request changed the filesystem")


def session(service, bash, work, image, writing):
    with tempfile.TemporaryFile() as errors:
        try:
            with shared_root(service, image, work, errors) as root:
                root.panel.settimeout(30)
                root.compositor.settimeout(30)
                if writing:
                    with fork_connection(root.shell) as link, command_terminal(
                            bash, root._replace(shell=link), work, errors) as (pty, process):
                        exchange(pty, b"")
                        editor(pty, process, persistent=True)
                        exit_shell(pty, process)
                with command_stream(bash, root, work, errors) as (terminal, shell):
                    terminal.settimeout(45)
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
                        terminal.sendall(b"cat /root/desktop-document\nexit 0\n")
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


def test(kind, writer, reader):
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
            session(["/usr/bin/env", "LINXNU_DURABILITY=write", *writer], reader, work, image, True)
            image.close()
            changed = digest(check.fileno())
            if initial == changed:
                raise ValueError("No change after a successful write")
            check_filesystem(kind.split("-")[0], check.fileno())
            session(reader, reader, work, check, False)
            if digest(check.fileno()) != changed or os.listdir(work) or digest(original.fileno()) != initial:
                raise ValueError("Unexpected change to the fixture, host directory or read-only volume")
        print(f"PASS {kind} editor save and shared writes verified in a fresh read-only session", flush=True)


if __name__ == "__main__":
    commands = [[*sys.argv[1:-2], Path(binary).resolve()] for binary in sys.argv[-2:]]
    for variant in ("ext4", "btrfs-16"):
        test(variant, *commands)
