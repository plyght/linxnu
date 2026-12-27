import fcntl
import hashlib
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import termios
from contextlib import redirect_stdout
from pathlib import Path
from uuid import uuid4

from aurora_partition import ROOT_SIZE, attached, media_handles, reader, require, run, table
from aurora_cycle import EDITED, PREPARED, receive, send
from aurora_payload import ROOT_SHA256
from attached import device_pair
from interactive import exchange
from partition_mount import USER, boundary, device_handles, owner, statfs
from session import command_stream, command_terminal, root_service
from shared_root import CWD, call
from applications import fork_connection
from media import MountRecord, RELEASED, check_commands, check_writable_space, completed_mount
import assets


ORIGINAL = b"existing home document\n"
EDIT = b"edited in Aurora Vim\n"
COMMANDS = {"bash": True, "cat": True, "vim": True}


def initialize(image, path, uid):
    require(shutil.disk_usage(path.parent).free >= ROOT_SIZE * 2 + (512 << 20),
            "Insufficient space for the disposable Aurora installation")
    with tempfile.TemporaryFile(dir=path.parent) as disk:
        with image.open("rb") as source:
            shutil.copyfileobj(source, disk, 1 << 20)
        disk.flush()
        fd = disk.fileno()
        subprocess.run(["build/aurora-pending"], env=dict(os.environ, LINXNU_SAMPLE_FD=str(fd),
                       LINXNU_DURABILITY="write"), pass_fds=(fd,), timeout=360, check=True)
        disk.seek(0)
        require(hashlib.file_digest(disk, "sha256").hexdigest() == ROOT_SHA256, "Pending Aurora install changed")
    with tempfile.TemporaryFile(dir=path.parent) as disk:
        receive(image, PREPARED, disk)
        table(disk, path, 4096, selected=uid.bytes_le)
    path.chmod(0o600)
    require(path.stat().st_size == ROOT_SIZE + (3 << 20), "Unexpected disposable disk size")


def commands(source, target, *, linux=False):
    require(not os.path.lexists(target.with_suffix(".s")) and not os.path.lexists(target.with_suffix(".parts")),
            "Unexpected pre-existing Aurora command output")
    with source as files:
        selection = files.select_desktop(3, ("cat", "vim"), linux=linux, profile="aurora")
    require(files.released and set(selection.names) == set(COMMANDS), "Missing installed editor")
    with (target / "edit.log").open("x") as log, redirect_stdout(log):
        selection.write(target.with_suffix(".s"), verbose=False)
    require("Selected Vim timeout" in (target / "edit.log").read_text().splitlines(), "Unverified Vim timer")
    resources = {"run/xdg/niri/config.kdl": Path("loader/niri.kdl").read_bytes()}
    assets.assemble(target, assets.serialize(resources), target / "config.s", linux, target / "config.bin")
    print("PASS prepared installed Bash, cat and Vim after read-only release", flush=True)


def note(channel, expected):
    call(channel, 56, CWD, 0, body=b"/home/linxnu/installed-note\0")
    metadata = call(channel, 80)
    require(struct.unpack_from("<4I", metadata, 16) == (0o100600, 1, 1100, 1101), "Changed document permissions")
    require(call(channel, 63, 0, 128, expected=len(expected)) == expected, "Unexpected note")
    call(channel, 57)
    return metadata[:16]


def edit(service, client, source, work, errors, record):
    def inspect(root):
        owner(root)
        statfs(root, False)
        check_writable_space(root.shell)
        require(check_commands(root) == COMMANDS, "Installed commands changed")
        note(root.shell, ORIGINAL)
        record.start()

    with root_service(service, source, work, errors, user=USER, preflight=inspect) as root:
        owner(root)
        statfs(root, True)
        with fork_connection(root.shell) as peer:
            identity = note(peer, ORIGINAL)
            with command_terminal(client, root, work, errors) as (terminal, shell):
                exchange(terminal, b"")
                fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack("4H", 27, 76, 0, 0))
                exchange(terminal, b"export TERM=xterm-256color; exec vim -Nu NONE -i NONE -n installed-note\r",
                         ORIGINAL.rstrip())
                exchange(terminal, b":set nobackup nowritebackup\r"
                         b":call setline(1, 'edited in Aurora Vim')\r:write\r", b"written")
                require(note(peer, EDIT) == identity and shell.poll() is None, "Live file identity changed")
                print("PASS a second Linux process read the edit on the same inode while Vim was still open", flush=True)
                require(terminal.write(b":quit\r") == 6 and shell.wait(timeout=30) == 0, "Vim did not exit cleanly")
    return identity


def readback(service, client, source, work, errors, identity):
    with root_service(service, source, work, errors, user=USER) as root:
        owner(root)
        statfs(root, False)
        require(check_commands(root) == COMMANDS and note(root.shell, EDIT) == identity, "Changed remounted note")
        with command_stream(client, root, work, errors) as (channel, shell):
            channel.settimeout(30)
            channel.sendall(b'test "$UID:$PWD" = "1100:/home/linxnu" && cat installed-note && exit 13; exit 14\n')
            channel.shutdown(socket.SHUT_WR)
            with channel.makefile("rb") as output:
                data = output.read(128)
            require(shell.wait(timeout=30) == 13 and data == EDIT, "Bash could not read the remounted document")
    print("PASS Aurora Bash and cat read the edited file after remount with the same owner, mode and inode", flush=True)


def roundtrip(image, path, work):
    uid = uuid4()
    initialize(image, path, uid)
    total = path.stat().st_size
    edges = boundary(path)
    target = work.parent
    record = MountRecord(uid, target / "mounts")

    def selection(parent, child):
        return uid, Path(parent).name, Path(child).name, total, 4096, 2 << 20, ROOT_SIZE, "ARM64 root"

    with attached(path, sector=4096) as (parent, child, fd):
        commands(reader([Path("build/fixture-inspect").resolve()], media_handles(fd, selection(parent, child)),
                        RELEASED), target)
    subprocess.run(["make", "mac-aurora-editor", "AURORA_WORK=" + str(target.relative_to(Path.cwd()))], check=True)
    target.with_suffix(".s").unlink()
    shutil.rmtree(target.with_suffix(".parts"))
    client = [target / "terminal"]
    with device_pair(path, writable=True, sector=4096) as nodes, tempfile.TemporaryFile() as errors:
        identity = edit([target / "writer"], client, device_handles(selection(*nodes)), work, errors, record)
        require(completed_mount(errors), "Missing partition flush, unmount or release")
        record.finish()
    require(not os.listdir(work) and boundary(path) == edges, "Unexpected edits outside the partition")
    with attached(path, sector=4096) as (parent, child, fd), tempfile.TemporaryFile() as errors:
        readback([target / "observer"], client, media_handles(fd, selection(parent, child)), work, errors, identity)
        log = os.pread(errors.fileno(), 16384, 0)
        require(log.count(RELEASED) == 1 and log.count(b"PASS btrfs unmounted, ") == 1, "Read-only release failed")
    require(not os.listdir(work) and boundary(path) == edges, "Disposable disk boundaries changed")
    print("PASS clean writable release, reattachment and unchanged bytes outside the Aurora partition", flush=True)
    with path.open("rb") as source, tempfile.TemporaryFile(dir=path.parent) as disk:
        source.seek(2 << 20)
        for _ in range(ROOT_SIZE >> 20):
            chunk = source.read(1 << 20)
            require(len(chunk) == 1 << 20 and disk.write(chunk) == len(chunk), "Incomplete test partition")
        disk.flush()
        send(image, disk, EDITED)


if __name__ == "__main__":
    run(roundtrip)
