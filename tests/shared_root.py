import fcntl
import hashlib
import mmap
import os
import select
import shutil
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from volumes import digest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from session import command_stream, root_image, session_owner, shared_root

HEADER = struct.Struct("<7q")
REPLY = struct.Struct("<qQ")
LOCK = struct.Struct("<hh4xqqi4x")
CWD = -100
DIGEST = 0x10000
WAL_REGION = 0x10003
WAL_BYTES = 32768


def read(sock, length):
    data = bytearray()
    while len(data) < length:
        chunk = sock.recv(length - len(data))
        if not chunk:
            raise ValueError("Unexpected shutdown during filesystem request")
        data.extend(chunk)
    return bytes(data)


def receive(sock, expected):
    status, count = REPLY.unpack(read(sock, REPLY.size))
    if status != expected or count > 32768:
        raise ValueError(f"Expected Linux result {expected}, received {status} and {count} bytes")
    return read(sock, count)


def call(sock, nr, a=0, b=0, c=0, body=b"", expected=0):
    sock.sendall(HEADER.pack(nr, a, b, c, 0, 0, len(body)) + body)
    return receive(sock, expected)


def check_cursors(peer):
    def icon(path):
        call(peer, 56, CWD, body=path)
        size, = struct.unpack_from("<Q", call(peer, 80), 48)
        flags, = struct.unpack_from("<Q", call(peer, 44), 80)
        if not flags & 1 or not 40 < size <= 32768:
            raise ValueError("Writable or oversized cursor file")
        data = call(peer, 63, 0, size, expected=size)
        call(peer, 57)
        return data

    prefix = b"/run/icons/niri/default/cursors/"
    shapes = {}
    for name in ("left_ptr", "pointer", "text", "vertical-text", "grab", "grabbing", "move", "crosshair",
                 "ew-resize", "ns-resize", "nwse-resize", "nesw-resize", "not-allowed"):
        path = prefix + name.encode("ascii") + b"\0"
        data = icon(path)
        if struct.unpack_from("<4I", data) != (0x72756358, 16, 0x10000, 2):
            raise ValueError("Missing Xcursor header")
        for i, size in enumerate((24, 48)):
            kind, nominal, offset = struct.unpack_from("<3I", data, 16 + 12*i)
            header = struct.unpack_from("<9I", data, offset)
            if kind != 0xfffd0002 or nominal != size or header[:6] != (36, kind, size, 1, size, size):
                raise ValueError("Wrong Xcursor image geometry")
            if max(header[6:8]) >= size or header[8]:
                raise ValueError("Wrong Xcursor hotspot or frame delay")
            pixels = memoryview(data)[offset + 36:offset + 36 + size*size*4].cast("I")
            if len(pixels) != size*size or set(pixels) != {0, 0xff112137, 0xfffaffff}:
                raise ValueError("Missing cursor outline, body or transparency")
        if data in shapes:
            raise ValueError(f"{name} unexpectedly matches {shapes[data]}")
        shapes[data] = name
    if shapes.get(icon(b"/run/icons/default/cursors/left_ptr\0")) != "left_ptr":
        raise ValueError("Missing fallback arrow for legacy Wayland clients")
    print(f"PASS {len(shapes)} read-only cursor shapes at 24 and 48 pixels and legacy arrow")


def check_digests(root):
    first, second, shell = root
    path = b"/usr/lib/ld-linux-aarch64.so.1\0"
    call(first, 437, CWD, 0o4000, 5, b"/bin/sh\0", -40)
    call(first, 437, CWD, 0o4000, 5, path)
    length, = struct.unpack_from("<Q", call(first, 80), 48)
    if not 65536 < length < 1 << 20 or not length % 65536:
        raise ValueError("Expected a loader with several blocks and a partial tail")
    data = bytearray()
    for offset in range(0, length, 32768):
        size = min(32768, length - offset)
        data.extend(call(first, 67, 0, size, offset, expected=size))
    expected = b"".join(hashlib.sha256(data[i:i + 65536]).digest() for i in range(0, length, 65536))
    call(second, DIGEST, 0, length, expected=-9)
    for peer in (second, shell):
        call(peer, 437, CWD, 0o4000, 5, path)
    call(shell, DIGEST, 0, length, expected=-13)
    for token, size, result in ((-1, length, -9), (256, length, -9), (0, 0, -22), (0, -1, -22),
                                (0, (32 << 20) + 1, -22), (0, length + 1, -8), (0, length - 1, -8)):
        if call(first, DIGEST, token, size, expected=result):
            raise ValueError("Invalid digest request returned bytes")
    for a, b, c in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
        first.sendall(HEADER.pack(DIGEST, 0, length, a, b, c, 0))
        if receive(first, -22):
            raise ValueError("Unexpected digest arguments produced output")
    call(first, DIGEST, 0, length, body=path, expected=-22)
    if (call(first, 63, 0, 17, expected=17) != data[:17] or call(first, DIGEST, 0, length) != expected or
            call(first, 63, 0, 15, expected=15) != data[17:32] or call(second, DIGEST, 0, length) != expected):
        raise ValueError("File hashes or independent read positions changed")
    for peer in root:
        call(peer, 57)
    call(first, DIGEST, 0, length, expected=-9)
    call(first, 56, CWD, body=path)
    call(first, DIGEST, 0, length, expected=-13)
    call(first, 57)
    call(first, 437, CWD, 0o4000, 5, b"/usr/bin\0")
    call(first, DIGEST, 0, length, expected=-13)
    call(first, 57)


def notifications(root):
    first, second, last = root
    call(first, 26, expected=-22)
    call(first, 26, 0o4001, 1, expected=-22)
    first.sendall(HEADER.pack(26, 0o4000, 1, 0, 0, 0, 0))
    data, fds, flags, _ = socket.recv_fds(first, REPLY.size, 1)
    if len(fds) != 1 or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
        raise ValueError("Missing inotify readiness socket")
    with socket.socket(fileno=fds[0]) as ready:
        if data + read(first, REPLY.size - len(data)) != REPLY.pack(0, 0):
            raise ValueError("Unexpected inotify descriptor")
        check_events(first, second, last, ready)
    print("PASS Linux file notifications across clients, duplicated handles and watch removal")


def check_events(first, second, last, ready):
    def pending(size):
        readable = bool(select.select([ready], [], [], 0)[0])
        if readable != bool(size) or call(first, 29, 1, 0x541b) != struct.pack("<i", size):
            raise ValueError(f"Expected {size} pending Linux notification bytes")

    path = b"/tmp/watched\0"
    directory = b"/tmp\0"
    call(first, 27, body=b"/tmp", expected=-22)
    call(first, 27, body=directory + b"ignored\0", expected=-22)
    call(second, 27, 0, 0x100, body=directory, expected=-9)
    call(first, 27, 0, 0x300, body=directory, expected=1)
    call(first, 23, expected=1)
    call(first, 25, 1, 3, expected=0o4000)
    call(first, 25, 0, 4, 0)
    call(first, 25, 1, 3)
    call(first, 25, 0, 4, 0o4000)
    call(first, 57)
    pending(0)
    call(first, 63, 1, 512, expected=-11)
    call(second, 56, CWD, 0o302, 0o600, path)
    call(second, 57)
    pending(32)
    call(first, 63, 1, 16, expected=-22)
    pending(32)
    call(last, 35, CWD, body=path)
    pending(64)
    events = call(first, 63, 1, 512, expected=64)
    if events != b"".join(struct.pack("<iIII16s", 1, mask, 0, 16, b"watched") for mask in (0x100, 0x200)):
        raise ValueError("File creation and removal events did not match across Linux processes")
    pending(0)
    call(first, 28, 1, 1)
    pending(16)
    if call(first, 63, 1, 512, expected=16) != struct.pack("<iIII", 1, 0x8000, 0, 0):
        raise ValueError("Missing watch removal notification")
    call(first, 63, 1, 512, expected=-11)
    pending(0)
    call(first, 57, 1)
    if not select.select([ready], [], [], 2)[0] or ready.recv(1):
        raise ValueError("Notification socket survived the last Linux close")


def check_clocks(peer):
    def nanos(data, offset=0):
        seconds, fraction = struct.unpack_from("<qq", data, offset)
        if not 0 <= fraction < 1_000_000_000:
            raise ValueError("Invalid Linux nanosecond field")
        return seconds * 1_000_000_000 + fraction

    path = b"/tmp/timestamp-check\0"
    earliest = time.time_ns() - 1_000_000_000
    start = nanos(call(peer, 113, 1, 16))
    wall = nanos(call(peer, 113, 0, 16))
    call(peer, 56, CWD, 0o302, 0o600, path)
    created = nanos(call(peer, 80), 88)
    time.sleep(0.125)
    call(peer, 64, body=b"x", expected=1)
    modified = nanos(call(peer, 80), 88)
    end = nanos(call(peer, 113, 1, 16))
    call(peer, 57)
    call(peer, 35, CWD, body=path)
    latest = time.time_ns() + 1_000_000_000
    if not (earliest <= wall <= latest and earliest <= created < modified <= latest):
        raise ValueError("Linux wall time and file timestamps must track the host clock")
    if not (0 <= start < end <= time.monotonic_ns() and end - start >= 100_000_000):
        raise ValueError("Linux monotonic clock stopped or used Unix time")
    print("PASS Linux wall time, monotonic intervals and file timestamps after idle")


def exercise(root):
    first, second, last = root
    for channel in root:
        channel.settimeout(20)
    check_cursors(first)
    check_digests(root)
    notifications(root)
    check_clocks(first)
    path = b"/tmp/desktop-check\0"
    opening = HEADER.pack(56, CWD, 2, 0, 0, 0, len(path))
    second.sendall(opening[:1])
    call(first, 56, CWD, 0o302, 0o600, path)
    payload = bytes(range(256)) * 128
    call(first, 64, body=payload, expected=len(payload))
    call(last, 63, 0, 1, expected=-9)
    second.sendall(opening[1:] + path[:2])
    call(first, 49, CWD, body=b"/tmp\0")
    call(last, 49, CWD, body=b"/etc\0")
    second.sendall(path[2:])
    receive(second, 0)
    for channel, working in zip(root, (b"/tmp\0", b"/\0", b"/etc\0")):
        if call(channel, 17, 0, 4096, expected=len(working)) != working:
            raise ValueError("Working directory leaked between clients")
    if call(second, 63, 0, len(payload), expected=len(payload)) != payload:
        raise ValueError("Temporary data did not cross the shared mount")
    call(second, 63, 0, 1)
    call(last, 56, CWD, 1, body=b"/etc/xdg/niri/config.kdl\0", expected=-30)
    call(last, 437, CWD, 0o4000, 5, path, -18)
    call(last, 437, CWD, 0o4010, 5, path, -22)
    call(last, 437, CWD, 0o4000, 0, path, -22)
    call(last, 437, CWD, 0o4000, 5, b"/etc/xdg/niri/config.kdl\0")
    if len(call(last, 44)) != 120 or len(call(last, 80)) != 128:
        raise ValueError("Missing Linux descriptor metadata")
    lock = LOCK.pack(1, 0, 0, 0, 0)
    call(first, 25, 0, 6, body=lock)
    call(second, 25, 0, 6, body=lock, expected=-11)
    if LOCK.unpack(call(second, 25, 0, 5, body=lock))[0] != 1:
        raise ValueError("A second client failed to detect an existing writer")
    call(first, 57)
    call(second, 25, 0, 6, body=lock)
    first.sendall(HEADER.pack(63, 0, 0, 0, 0, 0, 32769))
    if first.recv(1):
        raise ValueError("Oversized request accepted")
    last.sendall(opening[:20])
    last.shutdown(socket.SHUT_WR)
    if last.recv(1):
        raise ValueError("Truncated request accepted")
    if call(second, 67, 0, 16, 1000, expected=16) != payload[1000:1016]:
        raise ValueError("Healthy client lost access to the Linux mount")
    call(second, 57)


ACCOUNT_SCRIPT = rb"""set -eu
test "$HOME" = /home/linxnu && test "$PWD" = "$HOME"
test "$USER:$LOGNAME:$UID:$EUID" = linxnu:linxnu:1100:1100
test "$XDG_RUNTIME_DIR" = /run/user/1100
test "$(id -u):$(id -g):$(whoami)" = 1100:1101:linxnu
for dir in "$XDG_RUNTIME_DIR" /tmp/fontconfig; do
    test "$(stat -c '%u:%g:%a' "$dir")" = 1100:1101:700
done
if cd /root 2>/dev/null; then exit 31; fi
if echo saved 2>/dev/null > "$HOME/note"; then exit 32; fi
cd /tmp
/usr/bin/bash -c 'echo "$PWD:$HOME:$USER" > "$XDG_RUNTIME_DIR/note"'
cat "$XDG_RUNTIME_DIR/note"
python3.14 -I -B -S -c '
import posix as os
if os.stat("/etc/hostname").st_uid == 0:
    assert os.uname().nodename == "demo-42.lab"
assert os.getresuid() == (1100,) * 3
assert os.getresgid() == (1101,) * 3
assert os.getgroups() == []
assert os.stat("/run/user/1100/note").st_uid == 1100
fd = os.open("/tmp/editor", os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o640)
try:
    assert os.write(fd, b"save") == 4
    os.truncate("/tmp/editor", 3)
    assert os.pread(fd, 4, 0) == b"sav"
    os.chmod("/tmp/editor", 0o600, follow_symlinks=False)
    assert os.fstat(fd).st_mode & 0o777 == 0o600
    assert os.fstatvfs(fd).f_bsize == os.statvfs("/tmp").f_bsize > 0
    for target in (fd, "/tmp/editor"):
        os.chown(target, 1100, 1101)
        os.chown(target, -1, 1101)
        for uid, gid in ((0, -1), (-1, 0)):
            try:
                os.chown(target, uid, gid)
            except PermissionError:
                continue
            raise RuntimeError("ownership change accepted")
    st = os.fstat(fd)
    assert (st.st_uid, st.st_gid) == (1100, 1101)
finally:
    os.close(fd)
    os.unlink("/tmp/editor")
print("account ok")'
exit 0
"""


def command_timing(stream):
    stream.sendall(b"/usr/bin/true && echo ready || exit 98\n")
    if read(stream, 6) != b"ready\n":
        raise ValueError("Could not warm up the installed command")
    samples = []
    for _ in range(3):
        start = time.monotonic_ns()
        stream.sendall(b"for i in {1..30}; do /usr/bin/true || exit 98; done; echo ready\n")
        if read(stream, 6) != b"ready\n":
            raise ValueError("Repeated installed command failed")
        samples.append((time.monotonic_ns() - start) / 30000)
    print(f"Bash /usr/bin/true median {statistics.median(samples):.1f} us/command across three batches of 30")


def wal_region(peer, offset=0, access=3, expected=0):
    peer.sendall(HEADER.pack(WAL_REGION, 0, offset, access, 0, 0, 0))
    data, fds, flags, _ = socket.recv_fds(peer, REPLY.size, 1)
    try:
        if not data or flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC):
            raise ValueError("Missing SQLite memory descriptor reply")
        result = REPLY.unpack(data + read(peer, REPLY.size - len(data)))
        if result != (expected, 0) or len(fds) != int(expected == 0):
            raise ValueError(f"Unexpected WAL region reply {result} with {len(fds)} descriptors")
        if expected:
            return None
        info = os.fstat(fds[0])
        mode = os.O_RDWR if access == 3 else os.O_RDONLY
        if fcntl.fcntl(fds[0], fcntl.F_GETFL) & os.O_ACCMODE != mode:
            raise ValueError("Incorrect access mode for SQLite index memory")
        if (info.st_size, info.st_nlink, info.st_uid) != (WAL_BYTES, 0, os.geteuid()) or info.st_mode & 0o077:
            raise ValueError("Unprotected SQLite index memory")
        return mmap.mmap(fds[0], WAL_BYTES, flags=mmap.MAP_SHARED, prot=access)
    finally:
        for fd in fds:
            os.close(fd)


def check_wal(root):
    first, second, reader = root
    path = b"/tmp/shared-index.db-shm\0"
    exclusive, shared, unlock = (LOCK.pack(t, 0, 128, 1, 0) for t in (1, 0, 2))
    call(first, 56, CWD, 0o302, 0o600, path)
    call(second, 56, CWD, 2, 0, path)
    call(reader, 56, CWD, 0, 0, path)
    wal_region(first, expected=-13)
    call(first, 25, 0, 6, body=exclusive)
    call(first, 46, 0, 3)
    call(second, 25, 0, 6, body=shared, expected=-11)
    call(first, 25, 0, 6, body=shared)
    wal_region(first, expected=-13)
    call(first, 68, 0, 1, 2 * WAL_BYTES - 1, b"\0", 1)
    wal_region(first, 1, expected=-22)
    wal_region(first, access=7, expected=-22)
    wal_region(first, 32 * WAL_BYTES, expected=-22)
    wal_region(second, expected=-13)
    for peer in (second, reader):
        call(peer, 25, 0, 6, body=shared)
    wal_region(reader, expected=-13)
    with wal_region(first) as a, wal_region(second) as b, wal_region(reader, access=1) as c, \
            wal_region(second, WAL_BYTES) as other:
        a[:4] = b"live"
        b[4:8] = b"data"
        if c[:8] != b"livedata" or a[:8] != c[:8] or other[:8] != bytes(8):
            raise ValueError("Independent connections lost the WAL index or aliased adjacent regions")
        call(first, 25, 0, 6, body=unlock)
        wal_region(first, expected=-13)
        call(first, 25, 0, 6, body=exclusive, expected=-11)
        for peer in (second, reader):
            call(peer, 57)
        call(first, 25, 0, 6, body=exclusive)
        call(first, 46, 0, 3)
        call(first, 25, 0, 6, body=shared)
        call(first, 68, 0, 1, WAL_BYTES - 1, b"\0", 1)
        with wal_region(first) as fresh:
            if fresh[:] != bytes(WAL_BYTES) or a[:8] != b"livedata":
                raise ValueError("SQLite index reused a previous mapping after its exclusive reset")
    call(first, 57)
    call(first, 35, CWD, body=path)
    print("PASS independent Linux connections shared a locked WAL index and isolated the next generation")


def account(path, command, cwd, errors):
    with root_image(path) as image, shared_root(command, image, cwd, errors, user="linxnu") as root:
        if session_owner(root, "linxnu") != (1100, 1101):
            raise ValueError("Incorrect Linux account")
        for peer in root:
            if path.name == "ext4.img" and call(peer, 160)[65:130].rstrip(b"\0") != b"demo-42.lab":
                raise ValueError("Missing installed hostname")
            peer.settimeout(20)
            call(peer, 174, expected=1100)
            call(peer, 177, expected=1101)
            call(peer, 0x10001, 1101, expected=-13)
            call(peer, 56, CWD, body=b"/dev/null\0")
            for nr in (147, 149, 159):
                call(peer, nr, expected=-38)
            call(peer, 57)
            peer.settimeout(None)
        check_wal(root)
        with command_stream(command, root, cwd, errors) as (stream, shell):
            stream.settimeout(45)
            command_timing(stream)
            stream.sendall(ACCOUNT_SCRIPT)
            with stream.makefile("rb") as output:
                result = output.read(8192)
            if result != b"/tmp:/home/linxnu:linxnu\naccount ok\n" or shell.wait(timeout=20):
                raise ValueError(f"Incorrect child environment or permissions {result!r}")
    print(f"PASS {path.name} non-root Linux user, private runtime, child identity and read-only home")


def reject_account(path, command, cwd, name):
    with tempfile.TemporaryFile() as errors, root_image(path) as image:
        try:
            with shared_root(command, image, cwd, errors, user=name) as root:
                root.shell.settimeout(20)
                try:
                    call(root.shell, 174, expected=1100)
                except (ConnectionError, ValueError):
                    pass
        except ValueError as error:
            if str(error).startswith(("Expected a matching Linux filesystem and non-root account",
                                      "Linux filesystem failed")):
                return
            raise
    raise ValueError("Unexpected Linux account accepted")


def account_records(path, command, cwd, default_node):
    for name in ("root", "missing", "", "a" * 33, "../root", "0", "linxnu:"):
        reject_account(path, command, cwd, name)
    if path.name != "ext4.img":
        return
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / "account.img"
        shutil.copyfile(path, copy)
        original = b"root:x:0:0::/root:/usr/bin/bash\nlinxnu:!:1100:1101::/home/linxnu:/usr/bin/bash\n"
        with copy.open("r+b") as file, mmap.mmap(file.fileno(), 0) as image:
            start = image.find(original)
            if start < 0 or image.find(original, start + 1) >= 0:
                raise ValueError("Expected exactly one generated account file")
            hostname = b"demo-42.lab\n"
            offset = image.find(hostname)
            if offset < 0 or image.find(hostname, offset + 1) >= 0:
                raise ValueError("Expected exactly one generated hostname file")

            def set_shell(shell):
                suffix = b":/home/linxnu:/usr/bin/bash\n"
                value = (b":/home/linxnu:" + shell + b"\n").rjust(len(suffix), b"x")
                image[start:start + len(original)] = original.removesuffix(suffix) + value
                image.flush()

            for shell, node in ((b"/usr/bin/fish", b"Lab-Node.dev"), (b"/bin/zsh", b"demo-42.la?\n"),
                                (b"/usr/bin/sh", b"demo-42..ab\n"), (b"/bin/dash", b"demo\x0042.lab\n")):
                image[offset:offset + len(hostname)] = node
                set_shell(shell)
                with root_image(copy) as source, tempfile.TemporaryFile() as errors:
                    with shared_root(command, source, cwd, errors, user="linxnu") as root:
                        if session_owner(root, "linxnu") != (1100, 1101):
                            raise ValueError("Login shell changed the selected identity")
                        expected = node.ljust(65, b"\0") if node == b"Lab-Node.dev" else default_node
                        if any(call(peer, 160)[65:130] != expected for peer in root):
                            raise ValueError("Unexpected Linux nodename")
            for shell in (b"/bin/false", b"/bin/nologin", b"/tmp/bash", b"/bin/sh -i", b"fish", b""):
                set_shell(shell)
                reject_account(copy, command, cwd, "linxnu")
            for old, new in ((b"1100", b"0000"), (b"1101", b"0000"), (b"home", b"root"),
                             (b"root:x:0", b"r:x:1100"), (b"root:x:0:0::/root", b"linxnu::0:0::/roo"),
                             (b"/usr/bin/bash\n", b"/usr/bin/nope\n"), (b":!:", b":\0:")):
                image[start:start + len(original)] = original.replace(old, new)
                image.flush()
                reject_account(copy, command, cwd, "linxnu")
    print("PASS static Linux hostname and fallback for templates, empty labels and embedded NUL")
    print("PASS regular login shells accepted and disabled, malformed, missing and ambiguous Linux accounts refused")


def test(path, command, poll=False):
    before = digest(path)
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as errors:
        try:
            with root_image(path) as image, shared_root(command, image, cwd, errors) as root:
                default_node = call(root.shell, 160)[65:130]
                if poll:
                    fd = root.shell.fileno()
                    subprocess.run(["build/test-mixed-poll", str(fd)], pass_fds=(fd,),
                                   stdin=subprocess.DEVNULL, timeout=30, check=True)
                exercise(root)
            account(path, command, cwd, errors)
            account_records(path, command, cwd, default_node)
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:2048])
        if os.listdir(cwd) or digest(path) != before or log.count(b" unmounted, ") != 2:
            raise ValueError("Expected two clean unmounts and an unchanged host directory and image")
    print(f"PASS {path.name} shared temporary files, independent handles and locks, interrupted requests")


if __name__ == "__main__":
    poll = sys.argv[1:2] == ["--poll"]
    args = sys.argv[2 if poll else 1:]
    test(Path(args[0]), [*args[1:-1], Path(args[-1]).resolve()], poll)
