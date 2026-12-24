import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from arch_root import BASE, session
from volumes import digest

SCRIPT = rb"""
set -eu
python3.14 -I -S -B -c '
import _thread as t, posix as os
def pause():
    timer = t.allocate_lock()
    timer.acquire()
    assert not timer.acquire(timeout=.05)
def start(task):
    gate = t.allocate_lock()
    gate.acquire()
    def begin():
        gate.release()
        task()
    worker = t.start_joinable_thread(begin)
    assert gate.acquire(timeout=4)
    pause()
    return worker
r, w = os.pipe()
alias = os.dup(r)
os.close(r)
results = []
def receive():
    x = bytearray(3)
    y = bytearray(12)
    amount = os.readv(alias,[x,y])
    results.append((amount,bytes(x),bytes(y[:2])))
    os.write(1,b"worker-stdout\n")
reader = start(receive)
pr, pw = os.pipe2(os.O_NONBLOCK)
duplicate = os.dup(pr)
try:
    os.read(duplicate, 1)
    raise AssertionError("nonblocking read succeeded on empty pipe")
except BlockingIOError as e:
    assert e.errno == 11
assert not os.get_blocking(duplicate) and os.get_blocking(alias)
assert os.write(pw, b"x") == 1 and os.read(duplicate, 1) == b"x"
for fd in (duplicate, pr, pw):
    os.close(fd)
assert os.writev(w,[b"ab",b"cde"]) == 5
reader.join()
assert results == [(5,b"abc",b"de")]
os.close(w)
assert os.read(alias,1) == b""
os.close(alias)
r, w = os.pipe()
src = bytes(range(256))*128
def produce():
    for _ in range(24):
        assert os.write(w,src) == len(src)
    os.close(w)
writer = start(produce)
out = bytearray()
while True:
    data = os.read(r,2501)
    if not data: break
    out.extend(data)
writer.join()
assert out == src*24
os.close(r)
r, w = os.pipe()
errors = []
def send():
    try:
        for _ in range(128):
            os.write(w,src)
    except OSError as e:
        errors.append(e.errno)
writer = start(send)
os.close(r)
writer.join()
os.close(w)
assert errors == [32]
r, w = os.pipe()
b, c = os.pipe()
def blocked():
    try:
        os.read(r,1)
    except OSError as e:
        errors.append(e.errno)
reader = start(blocked)
os.close(r)
os.dup2(b,r)
assert os.write(c,b"next") == 4
reader.join()
assert errors == [32,9]
assert os.read(r,4) == b"next"
os.close(r)
os.close(b)
os.close(c)
os.close(w)
r, w = os.pipe()
eof = []
reader = start(lambda: eof.append(os.read(r,1)))
os.close(w)
reader.join()
assert eof == [b""]
os.close(r)
print("bytes",len(out),"closed",*errors)
'
if python3.14 -I -S -B -c '
import _thread as t, posix as os
r,w = os.pipe()
gate = t.allocate_lock()
gate.acquire()
def wait():
    gate.release()
    os.read(r,4)
handle=t.start_joinable_thread(wait)
assert gate.acquire(timeout=3)
assert not gate.acquire(timeout=.05)
os._exit(27)
'; then exit 51; else echo cancelled=$?; fi
cat /usr/lib/os-release | gawk -F= '$1 == "ID" {print $2}'
"""
EXPECTED = b"""worker-stdout
bytes 786432 closed 32 9
cancelled=27
archarm
"""
INPUT = rb"""exec python3.14 -I -B -S -c '
import _thread as t, posix as os
lock = t.allocate_lock()
lock.acquire()
events = []
def receive():
    lock.release()
    try:
        events.append(os.read(0, 1))
    except OSError as error:
        events.append(error.errno)
worker = t.start_joinable_thread(receive)
assert lock.acquire(timeout=4)
assert not lock.acquire(timeout=.05)
"""


def inherited(command, directory, exit_group):
    if exit_group:
        script = INPUT + b"os._exit(41)\n'\n"
    else:
        script = INPUT + b'os.close(0)\nworker.join()\nprint("closed-stdin", events)\n' + b"'\n"
    image = BASE / "ext4.img"
    before = digest(image)
    with image.open("rb") as f:
        env = dict(os.environ, LINXNU_SAMPLE_FD=str(f.fileno()))
        env.pop("LINXNU_SAMPLE_GPT", None)
        with subprocess.Popen(command, cwd=directory, pass_fds=(f.fileno(),), env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              start_new_session=True) as proc:
            with proc.stdin as feed:
                proc.stdin = None
                feed.write(script)
                feed.flush()
                try:
                    out, err = proc.communicate(timeout=45)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.communicate()
                    raise SystemExit("Inherited stream cancellation timed out")
    if (proc.returncode != (41 if exit_group else 0) or out != (b"" if exit_group else b"closed-stdin [9]\n")
            or b"PASS ext4 unmounted," not in err or digest(image) != before or list(directory.iterdir())):
        raise SystemExit(f"Inherited stream cancellation failed {proc.returncode} {out!r} {err!r}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Missing Arch root command")
    command = [str(Path(a).absolute()) if Path(a).exists() else a for a in sys.argv[1:]]
    with tempfile.TemporaryDirectory() as root:
        cwd = Path(root)
        for kind in ("ext4", "btrfs-16"):
            session(command, cwd, BASE / (kind + ".img"), 0, SCRIPT, EXPECTED)
            print(f"PASS {kind} threaded pipe transfer, vectored I/O, EOF, EPIPE, descriptor reuse and exit")
        inherited(command, cwd, False)
        inherited(command, cwd, True)
        print("PASS blocked inherited input cancelled on close and group exit")
