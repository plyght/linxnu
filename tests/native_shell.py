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
    print("PASS native shell, ramfs redirection, scripts, path rejection, EOF and exit status")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: python3 tests/native_shell.py [runner ...] build/native-shell")
    test([str(Path(arg).absolute()) if Path(arg).exists() else arg for arg in sys.argv[1:]])
