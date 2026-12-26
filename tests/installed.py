import mmap
import shutil
import struct
import sys
import tempfile
from pathlib import Path

from niri_root import session
from volumes import digest, invoke, reject

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from compose import UTILITIES, utilities
from elf import require
from installed import mounted, root_image
from program_selection import exercise

SCRIPT = rb"""set -eu -o pipefail
/bin/sh -c 'echo child'
/usr/bin/printf 'select\nalpha\nbeta\nalpha\n' | sort | uniq -c
seq 1 32 | tr '\n' ' ' | wc -w
mkdir /tmp/cache
touch /tmp/cache/empty
stat -c %s /tmp/cache/empty
basename /usr/lib/libc.so.6
dirname /usr/bin/sh
/usr/bin/pwd
readlink /bin/sh
uname -s
id -u
whoami
date -u -d @0 +%Y-%m-%d
env | sort | head -n 1
echo 'one:two:three' | tee /tmp/note | cut -d: -f2
cat /tmp/note | head -n 1 | tail -n 1
/usr/bin/true
if /usr/bin/false; then exit 21; else echo "false $?"; fi
exit 17
"""
EXPECTED = b"""child
      2 alpha
      1 beta
      1 select
32
0
libc.so.6
/usr/bin
/
bash
Linux
0
root
1970-01-01
HOME=/root
two
one:two:three
false 1
"""


def inspect(reader, work, image, extra):
    before = digest(image)
    with root_image(image) as root, mounted(reader, root) as files:
        names = files.inventory()
        require(names == files.inventory() and "sh" not in names and {"bash", "cat", *UTILITIES} <= set(names),
                "Invalid executable inventory")
        graphs = files.programs(("bash", "cat", *UTILITIES, "bashbug"))
        require(set(files.scripts) == {Path("usr/bin/bashbug")}, "missing measured Bash script")
        require(len(graphs) == 26 and len(files.paths) == 30, "incorrect installed program closure")
        require(all(files.images[Path(name)].data == data for name, data in extra.items()),
                "loaded programs differ from signed coreutils files")
        for names in (("cat",), ("bashbug",), ("bash", "bash"), ("bash", "../cat"), ("bash", "unavailable")):
            try:
                files.programs(names)
            except ValueError:
                continue
            raise ValueError("invalid program list accepted")
    with image.open("rb") as source:
        path = b"/usr/lib/os-release"
        packet = struct.pack("<H", len(path)) + path + b"\0\0"
        result = invoke(reader, work, source.fileno(), script=packet)
        require(result.returncode == 0 and result.stdout == struct.pack("<q", -8),
                "reader exposed non-ELF content")
        for path in (b"/usr/bin/../lib/libc.so.6", b"/usr/bin/sh\0junk", b"/etc/passwd",
                     b"usr/bin/sh", b"/usr/bin//sh", b"/usr/bin/.", b"/lib/.."):
            packet = struct.pack("<H", len(path)) + path + b"\0\0"
            reject(invoke(reader, work, source.fileno(), script=packet))
        reject(invoke(reader, work, source.fileno(), script=b"\xff\x00truncated"))
        repeated = invoke(reader, work, source.fileno(), script=b"\x08\x00/usr/bin" * 2 + b"\0\0")
        require(repeated.returncode == 125, "Reader allowed repeated unbounded directory scans")
    require(digest(image) == before, "inspection changed the Linux image")


def test(reader, command):
    exercise()
    extra = utilities()
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder) / "work"
        work.mkdir()
        disk = Path(folder) / "changed.img"
        for kind in ("ext4", "btrfs-16"):
            path = Path("build/desktop-roots", kind + ".img")
            size = path.stat().st_size
            inspect(reader, work, path, extra)
            session(command, work, path, SCRIPT, EXPECTED, 17, size)
            print(f"PASS {kind} 26 installed commands, identity, metadata, temporary files and pipelines", flush=True)
            session(command, work, path, b"test ! -e /tmp/note && /usr/bin/lua -v\n", b"", 126, size)
            session(command, work, path, b"/usr/bin/bashbug --version\n", b"", 126, size)
            shutil.copyfile(path, disk)
            with disk.open("r+b") as f, mmap.mmap(f.fileno(), 0) as image:
                page = extra["usr/bin/sort"][:4096]
                offset = image.find(page)
                require(offset >= 0 and image.find(page, offset + 1) < 0, "expected one coreutils ELF header")
                image[offset + 1023] ^= 1
                image.flush()
            session(command, work, disk, b"echo ready\n/usr/bin/sort --version\n", b"ready\n", 126, size)
            print(f"PASS {kind} refused unprepared and changed installed executables", flush=True)


if __name__ == "__main__":
    test(*([*sys.argv[1:-2], Path(p).resolve()] for p in sys.argv[-2:]))
