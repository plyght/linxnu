import mmap
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from arch_root import BASE, change, session

SCRIPT = rb"""
set -eu
echo begin
read -r key total unit < /proc/meminfo
test "$key" = MemTotal:
test "$unit" = kB
echo "memory $total"
read -r uptime idle < /proc/uptime
python3.14 -I -B -S -c '
import posix as os, sys, time
os.chdir("/proc")
fd = os.open("./meminfo", os.O_RDONLY)
st = os.fstat(fd)
assert st.st_size == 0 and st.st_ino == os.stat("/proc/meminfo").st_ino
raw = os.pread(fd, 8192, 0)
assert os.read(fd, 3) == b"Mem"
alias = os.dup(fd)
os.close(fd)
child = os.fork()
if not child:
    os._exit(0 if os.read(alias, 2) == raw[3:5] else 1)
assert os.waitpid(child, 0) == (child, 0)
assert os.lseek(alias, 0, 1) == 5
assert os.read(alias, 8192) == raw[5:] and os.read(alias, 1) == b""
assert os.lseek(alias, 0, 0) == 0 and os.read(alias, 8192) == raw
os.close(alias)
memory = {key: int(rest.split()[0]) for key, rest in (line.split(b":", 1) for line in raw.splitlines())}
assert memory[b"MemTotal"] == int(sys.argv[1])
assert memory[b"MemTotal"] // 16 == os.sysconf("SC_PHYS_PAGES")
assert 0 <= memory[b"MemFree"] <= memory[b"MemTotal"]
start = time.monotonic()
fd = os.open("uptime", os.O_RDONLY)
data = os.pread(fd, 100, 0)
up, idle = map(float, data.split())
assert up >= start - .011 and up >= float(sys.argv[2]) and idle >= 0
for name in ("time", "monotonic", "process_time", "thread_time"):
    assert 0 < time.get_clock_info(name).resolution <= 1
process = time.process_time_ns()
thread = time.thread_time_ns()
time.sleep(0)
start = time.monotonic_ns()
time.sleep(.025)
assert time.monotonic_ns() - start >= 25000000
assert time.thread_time_ns() >= thread >= 0 and time.process_time_ns() >= process >= 0
assert os.read(fd, 100) == data
os.close(fd)
fd = os.open("/proc/uptime", os.O_RDONLY)
assert float(os.read(fd, 100).split()[0]) > up
os.close(fd)
print("clocks and sleep")
' "$total" "$uptime"
python3.14 -I -B -S -c '
import _thread as t, posix as os
affinity = os.sched_getaffinity(0)
assert affinity and os.sched_getaffinity(os.getpid()) == affinity
print("allowed", *sorted(affinity), flush=True)
pages = os.sysconf("SC_PHYS_PAGES")
assert os.sysconf("SC_PAGESIZE") == 16384 and 0 <= os.sysconf("SC_AVPHYS_PAGES") <= pages
print("pages", pages, flush=True)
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
        assert os.sysconf("SC_PHYS_PAGES") == pages and 0 <= os.sysconf("SC_AVPHYS_PAGES") <= pages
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
import _thread as t, posix as os, time
locked = t.allocate_lock()
ready = t.allocate_lock()
sleeping = t.allocate_lock()
locked.acquire()
ready.acquire()
sleeping.acquire()
def wait():
    ready.release()
    locked.acquire(timeout=5)
def nap():
    sleeping.release()
    time.sleep(120)
child = t.start_joinable_thread(wait)
sleeper = t.start_joinable_thread(nap)
assert ready.acquire(timeout=5) and sleeping.acquire(timeout=5)
time.sleep(.01)
os._exit(23)
'; then exit 42; else echo group=$?; fi
echo joined
"""
EXPECTED = b"""begin
memory %d
clocks and sleep
allowed %s
pages %d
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
    if sys.platform == "darwin":
        memory = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"]))
    else:
        memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGESIZE")
    expected = EXPECTED % (memory // 1024, b" ".join(str(cpu).encode() for cpu in cpus), memory // 16384)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        cwd = root / "work"
        cwd.mkdir()
        for kind in ("ext4", "btrfs-16"):
            used = session(command, cwd, BASE / (kind + ".img"), 0, SCRIPT, expected)
            print(f"PASS {kind} shared offsets, 20 concurrent workers, CPU mask {list(cpus)}, "
                  f"{memory // 16384} physical pages of 16 KiB, "
                  f"proc snapshots, clocks, sleep, group exit, fork and exec after join, {used} bytes")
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
