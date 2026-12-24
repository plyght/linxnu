import os
import pty
import subprocess
import sys
import tempfile
from pathlib import Path


def check(command, cwd, script, expected, status):
    try:
        result = subprocess.run(command, cwd=cwd, input=script, capture_output=True, timeout=45)
    except subprocess.TimeoutExpired as error:
        raise SystemExit(f"Shell timed out: stdout={error.stdout!r} stderr={error.stderr!r}")
    if result.returncode != status or result.stdout != expected:
        raise SystemExit(f"Expected exit {status} and {expected!r}, got exit {result.returncode} "
                         f"and {result.stdout!r}\nstderr={result.stderr!r}")
    if any(cwd.iterdir()) or (cwd.parent / "escape").exists():
        raise SystemExit("A Linux shell file reached the host filesystem")
    sys.stdout.buffer.write(result.stdout)
    sys.stdout.flush()


def interactive(command, cwd):
    master, slave = pty.openpty()
    try:
        with subprocess.Popen(command, cwd=cwd, stdin=slave, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as shell:
            try:
                os.write(master, b'echo "terminal=$((7*6))"\nexit 0\n')
                out, err = shell.communicate(timeout=45)
            finally:
                if shell.poll() is None:
                    shell.kill()
            if (shell.returncode or b"BusyBox v1.37.0" not in out or
                    b"terminal=42\n" not in out or err.count(b"linxnu> ") < 2):
                raise SystemExit(f"Terminal session failed: {out!r} {err!r}")
            print("PASS interactive BusyBox ash, prompt, arithmetic and exit")
    finally:
        os.close(master)
        os.close(slave)


def console(command, cwd):
    script = b'echo hello > note\nread -r msg < note\necho "$msg $((6*7))"\nexit 17\n'
    result = subprocess.run([*command, "--console"], cwd=cwd, input=script,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=45)
    if (result.returncode != 17 or b"hello 42\n" not in result.stdout or
            result.stdout.count(b"linxnu> ") < 4 or any(cwd.iterdir())):
        raise SystemExit(f"Console session failed: {result.returncode} {result.stdout!r}")
    for args in (["--unknown"], ["--console", "disk"]):
        bad = subprocess.run([*command, *args], cwd=cwd, input=script, capture_output=True, timeout=10)
        if bad.returncode != 64 or bad.stdout or not bad.stderr.startswith(b"Usage:"):
            raise SystemExit("Unexpected shell argument accepted")
    print("PASS window prompt, RAM file round trip, exit status and argument rejection")


def test(command):
    first = b"""echo "ash ready"
read -r entered || exit 9
hello Aurora
echo "input=$entered"
for n in 2 3 4; do echo "square=$((n*n))"; done
echo 'alpha beta' > note
read -r value < note || exit 10
echo "saved=$value"
echo 'n=17' > script
echo 'echo "answer=$((n*3))"' >> script
. ./script
if echo blocked > ../escape; then exit 11; fi
echo "stdout restored"
"""
    second = b"""if read -r old < note; then exit 12; fi
echo "fresh ramfs"
exit 21
"""
    with tempfile.TemporaryDirectory() as root:
        cwd = Path(root) / "work"
        cwd.mkdir()
        check(command, cwd, first,
              b"ash ready\ninput=hello Aurora\nsquare=4\nsquare=9\nsquare=16\nsaved=alpha beta\nanswer=51\nstdout restored\n", 0)
        check(command, cwd, second, b"fresh ramfs\n", 21)
        interactive(command, cwd)
        console(command, cwd)
    print("PASS native shell, ramfs redirection, scripts, path rejection, EOF and exit status")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: python3 tests/native_shell.py [runner ...] build/native-shell")
    test([str(Path(arg).absolute()) if Path(arg).exists() else arg for arg in sys.argv[1:]])
