import mmap
import re
import shutil
import sys
import tempfile
from pathlib import Path

from volumes import digest, invoke

BASE = Path("build/niri-roots")
ELFS = Path("build/desktop/usr")
SCRIPT = rb"""set -eu
test ! -e /tmp/sample.kdl
python3.14 -I -B -S -c '
import _thread as t, posix as os
data = b"layout {\n    gaps 12\n    border {\n        width 3\n    }\n}\n"
def write_config():
    fd = os.open("/tmp/sample.kdl", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    assert os.write(fd, data) == len(data)
    os.close(fd)
worker = t.start_joinable_thread(write_config)
worker.join()
fd = os.open("/tmp/sample.kdl", os.O_RDONLY)
assert os.read(fd, 4096) == data
os.close(fd)
print("config ready", flush=True)'
/usr/bin/niri --version
/usr/bin/niri validate --config /tmp/sample.kdl
echo valid=$?
echo 'layout {' > /tmp/sample.kdl
exec /usr/bin/niri validate --config /tmp/sample.kdl
"""
EXPECTED = b"config ready\nniri 26.04 (v26.04-modified)\nvalid=0\n"
FRESH = b"test ! -e /tmp/sample.kdl && echo fresh\n"
DENIED = b"echo ready\n/usr/bin/niri --version\n"


def session(command, cwd, path, script, expected, status, size=128 << 20):
    before = digest(path)
    with path.open("rb") as f:
        result = invoke(command, cwd, f.fileno(), script=script)
    if digest(path) != before:
        raise SystemExit("Niri root image changed")
    stats = re.search(rb"PASS (ext4|btrfs) unmounted, (\d+) reads, (\d+) bytes requested, (\d+) bytes available",
                      result.stderr)
    if (result.returncode != status or result.stdout != expected or not stats or
            int(stats[2]) <= 0 or not 0 < int(stats[3]) < int(stats[4]) or int(stats[4]) != size):
        raise SystemExit(f"Unexpected Niri result {result!r}")
    if script.endswith(SCRIPT) and any(text not in result.stderr for text in (
            b'loaded config from "/tmp/sample.kdl"', b"config is valid", b"error parsing KDL",
            b"unclosed curly braces")):
        raise SystemExit(f"Missing config diagnostics {result.stderr!r}")
    if status == 126 and b"Permission denied" not in result.stderr:
        raise SystemExit("A modified desktop executable or library was reached")
    return int(stats[3])


def change(path, name, source=None):
    if source is None:
        with (ELFS / name).open("rb") as f:
            page = f.read(4096)
    else:
        page = source[:4096]
    with path.open("r+b") as f, mmap.mmap(f.fileno(), 0) as image:
        pos = image.find(page)
        if len(page) != 4096 or pos < 0 or pos % 4096 or image.find(page, pos + 1) != -1:
            raise SystemExit("Expected one complete ELF page")
        image[pos + 1023] ^= 1


def test(command):
    with tempfile.TemporaryDirectory() as folder:
        cwd = Path(folder) / "work"
        cwd.mkdir()
        disk = Path(folder) / "changed.img"
        for kind in ("ext4", "btrfs-16"):
            image = BASE / (kind + ".img")
            full = session(command, cwd, image, SCRIPT, EXPECTED, 1)
            shell = session(command, cwd, image, FRESH, b"fresh\n", 0)
            if full < shell + 40000000:
                raise SystemExit("Niri dependencies were not read on demand")
            print(f"PASS {kind} Bash, threaded Python and Niri validation, status 0 and 1, {full} bytes read")
            for name in ("bin/niri", "lib/libinput.so.10"):
                shutil.copyfile(image, disk)
                change(disk, name)
                session(command, cwd, disk, DENIED, b"ready\n", 126)
        print("PASS changed Niri executable and library refused, roots unchanged")


if __name__ == "__main__":
    if not sys.argv[1:]:
        raise SystemExit("Missing Niri root command")
    test([str(Path(a).absolute()) if Path(a).exists() else a for a in sys.argv[1:]])
