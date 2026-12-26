import mmap
import os
import shutil
import sys
import tempfile
from pathlib import Path

from arch_root import BASE, change, session

SCRIPT = rb"""
set -eu
echo begin
python3.14 -I -B -S -c '
import _thread as t, posix as os
affinity = os.sched_getaffinity(0)
assert affinity and os.sched_getaffinity(os.getpid()) == affinity
print("allowed", *sorted(affinity), flush=True)
try:
    os.sched_getaffinity(2147483647)
except ProcessLookupError:
    pass
else:
    raise AssertionError("foreign process visible")
path = "/usr/lib/os-release"
fd = os.open(path, os.O_RDONLY)
initial = os.pread(fd, 100, 0)
assert initial.startswith(b"NAME=") and os.read(fd, 5) == initial[:5]
count = 4
ready = [t.allocate_lock() for _ in range(count)]
release = [t.allocate_lock() for _ in range(count)]
for lock in ready + release:
    lock.acquire()
seen = {}
local = t._local()
local.id = -1
def job(i):
    local.id = i
    try:
        assert os.sched_getaffinity(t.get_native_id()) == affinity == os.sched_getaffinity(os.getpid())
        alias = os.dup(fd)
        data = os.read(alias, 5)
        assert os.pread(alias, 4, 0) == b"NAME"
        private = os.open(path, os.O_RDONLY)
        assert os.read(private, 4) == b"NAME"
        os.close(private)
        os.close(alias)
        seen[i] = (t.get_native_id(), data)
    finally:
        ready[i].release()
    assert release[i].acquire(timeout=6)
    assert local.id == i
workers = [t.start_joinable_thread(lambda i=i: job(i)) for i in range(count)]
errors = []
try:
    for lock in ready:
        assert lock.acquire(timeout=5)
    assert len(seen) == count and local.id == -1
    assert all(os.sched_getaffinity(tid) == affinity for tid, _ in seen.values())
    assert len({t.get_native_id()} | {item[0] for item in seen.values()}) == count + 1
    assert sorted(item[1] for item in seen.values()) == sorted(initial[p:p+5] for p in range(5,25,5))
    assert os.lseek(fd, 0, 1) == 25
    try:
        pid = os.fork()
        if not pid: os._exit(9)
    except OSError as e:
        errors.append(e.errno)
    try:
        os.execv("/usr/bin/cat", ["cat", path])
    except OSError as e:
        errors.append(e.errno)
    try:
        os.open(path, os.O_WRONLY)
    except OSError as e:
        errors.append(e.errno)
finally:
    for lock in release:
        lock.release()
    for worker in workers:
        worker.join()
assert errors == [11, 16, 30]
assert os.read(fd, 6) == initial[25:31]
print("workers", count, "shared", os.lseek(fd, 0, 1), "fork exec write", *errors, flush=True)
gate = t.allocate_lock()
gate.acquire()
waiting = [t.allocate_lock() for _ in range(20)]
for lock in waiting:
    lock.acquire()
def pause(lock):
    lock.release()
    with gate:
        pass
tasks = []
try:
    for lock in waiting:
        tasks.append(t.start_joinable_thread(lambda lock=lock: pause(lock)))
    assert all(lock.acquire(timeout=5) for lock in waiting)
    print("concurrent", len(tasks), flush=True)
finally:
    gate.release()
    for task in tasks:
        task.join()
pid = os.fork()
if not pid:
    os.execv("/usr/bin/dash", ["dash", "-c", "echo child"])
assert os.waitpid(pid, 0) == (pid,0)
os.close(fd)
os.execv("/usr/bin/lua", ["lua", "-e", "print(6*7)"])
'
echo resumed
cat /usr/lib/os-release | gawk -F= '$1 == "ID" {print $2}'
if python3.14 -I -B -S -c '
import _thread as t, posix as os
locked = t.allocate_lock()
ready = t.allocate_lock()
locked.acquire()
ready.acquire()
def wait():
    ready.release()
    locked.acquire(timeout=5)
child = t.start_joinable_thread(wait)
assert ready.acquire(timeout=5)
os._exit(23)
'; then exit 42; else echo group=$?; fi
echo joined
"""
EXPECTED = b"""begin
allowed %s
workers 4 shared 31 fork exec write 11 16 30
concurrent 20
child
42
resumed
archarm
group=23
joined
"""


def test(command):
    cpus = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else range(os.cpu_count())
    expected = EXPECTED % b" ".join(str(cpu).encode() for cpu in cpus)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        cwd = root / "work"
        cwd.mkdir()
        for kind in ("ext4", "btrfs-16"):
            used = session(command, cwd, BASE / (kind + ".img"), 0, SCRIPT, expected)
            print(f"PASS {kind} shared offsets, 20 concurrent workers, CPU mask {list(cpus)}, "
                  f"fork and exec after join, {used} bytes")
        image = root / "mutated.img"
        denied = b'python3.14 -I -B -S -c "print(42)"\n'
        change(image, "lib/libpython3.14.so.1.0")
        session(command, cwd, image, 0, denied, b"", 126)
        shutil.copyfile(BASE / "ext4.img", image)
        marker = b'"""Cache lines from Python source files.'
        with image.open("r+b") as stream, mmap.mmap(stream.fileno(), 0) as data:
            pos = data.find(marker)
            if pos < 0 or pos % 4096 or data.find(marker, pos + 1) != -1:
                raise SystemExit("Cannot identify signed linecache.py")
            data[pos] ^= 1
        session(command, cwd, image, 0, denied, b"", 126)
        print("PASS changed Python library and signed startup module refused")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Missing Arch root command")
    test([str(Path(a).absolute()) if Path(a).exists() else a for a in sys.argv[1:]])
