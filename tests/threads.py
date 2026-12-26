import re
import subprocess
import sys
import tempfile
from pathlib import Path

SUCCESS = b"guest pass TLS, x18, SIMD, mutex, barrier, condvar, join, reuse, futex\n"
STATS = rb"status=(\d+) clone3=(\d+) clone=(\d+) waits=(\d+) wakes=(\d+) moves=(\d+) timeout=(\d+) eagain=(\d+) clears=(\d+)\n"


def test(command, legacy, group):
    args = command + (["--legacy"] if legacy else []) + (["group"] if group else [])
    run = subprocess.run(args, capture_output=True, timeout=30)
    expected = 23 if group else 0
    result = re.fullmatch(STATS, run.stderr)
    if not result or run.returncode != expected or run.stdout != (b"" if group else SUCCESS):
        raise SystemExit(f"thread guest failed {args} {run.returncode} {run.stdout!r} {run.stderr!r}")
    status, modern, old, waits, wakes, moves, timeouts, races, clears = map(int, result.groups())
    count = 1 if group else 39
    if status != expected or clears != count + 1 or (modern, old) != ((0, count) if legacy else (count, 0)):
        raise SystemExit(f"clone or clear-TID mismatch {args} {run.stderr!r}")
    if moves != 1 or waits != wakes + timeouts + int(group):
        raise SystemExit(f"wait or requeue mismatch {args} {run.stderr!r}")
    if not group and (wakes < 1 or timeouts != 2 or races < 1):
        raise SystemExit(f"futex mismatch {args} {run.stderr!r}")
    print(run.stderr.decode().strip())


def timers(command):
    run = subprocess.run([*command, "timers"], capture_output=True, timeout=10)
    result = re.fullmatch(STATS, run.stderr)
    if run.returncode or run.stdout or not result or int(result[1]):
        raise SystemExit(f"Timer pointer checks failed {run!r}")
    print("PASS hosted sleep faults and optional clock resolution output")


def reference(runner):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
    from elf import ROOT, ELFS, load

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for name in ("libc.so.6", "ld-linux-aarch64.so.1"):
            key = Path("usr/lib", name)
            (root / name).write_bytes(load(ROOT / key, ELFS[key]).data)
        loader = root / "ld-linux-aarch64.so.1"
        loader.chmod(0o700)
        base = [*runner, str(loader), "--inhibit-cache", "--library-path", str(root), "build/thread-guest.elf"]
        for group in (False, True):
            result = subprocess.run(base + (["group"] if group else []), timeout=45, capture_output=True)
            if (result.returncode != (23 if group else 0) or result.stderr or
                    result.stdout != (b"" if group else SUCCESS)):
                raise SystemExit(f"Linux thread reference failed {result!r}")
    print("PASS original Linux pthread fixture with Arch glibc, normal and group exit")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("expected thread executable")
    if sys.argv[1] == "--reference":
        reference(sys.argv[2:])
        raise SystemExit(0)
    timers(sys.argv[1:])
    for legacy in (False, True):
        for group in (False, True):
            test(sys.argv[1:], legacy, group)
