import subprocess
import sys
import tempfile
from pathlib import Path


def session(command, cwd, script, status, expected, console=False):
    args = [*command, "--console"] if console else command
    result = subprocess.run(args, cwd=cwd, input=script, capture_output=True, timeout=45)
    if result.returncode != status or result.stdout != expected:
        raise SystemExit(f"Unexpected shell result {result.returncode} {result.stdout!r} {result.stderr!r}")
    if any(cwd.iterdir()) or (cwd.parent / "escape").exists():
        raise SystemExit("A shell file reached the host")
    return result.stderr


def test(command):
    first = b"""echo "app=$0 pid=$$"
pwd
echo 'var=7' > script
echo 'echo "square=$((var*var))"' >> script
. ./script
read -r line
from-input
echo "line=$line"
echo 'alpha beta' > note
read -r first second < note
printf 'words=%s|%s\\n' "$first" "$second"
if echo x > ../escape; then exit 11; fi
if echo x > /outside; then exit 12; fi
echo "restored"
exit 21
"""
    expected = b"app=/bin/sh pid=1\n/\nsquare=49\nline=from-input\nwords=alpha|beta\nrestored\n"
    with tempfile.TemporaryDirectory() as root:
        cwd = Path(root) / "work"
        cwd.mkdir()
        err = session(command, cwd, first, 21, expected)
        if err.count(b"Permission denied") != 2:
            raise SystemExit(f"Unexpected path errors {err!r}")
        session(command, cwd, b"if read -r old < note; then exit 9; fi\necho fresh\n", 0, b"fresh\n")
        err = session(command, cwd, b'echo "live $((7+9))"\nexit 0\n', 0, b"live 16\n", True)
        if err.count(b"linxnu> ") < 2:
            raise SystemExit(f"Interactive input failed {err!r}")
    print(f"PASS {Path(command[-1]).name}, Alpine dynamic loader, RELRO, RAM files, scripts and input")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Missing shell executable")
    test([str(Path(arg).absolute()) if Path(arg).exists() else arg for arg in sys.argv[1:]])
