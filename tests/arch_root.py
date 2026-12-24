import mmap
import re
import shutil
import sys
import tempfile
from pathlib import Path

from volumes import digest, invoke, reject, table

BASE = Path("build/arch-roots")
ELFS = Path("build/arch/usr")
SCRIPT = rb"""set -eu
printf 'shell=%s %s\n' "$0" "$BASH_VERSION"
test ! -e /sample
test ! -e /volume
pwd
cat /usr/lib/os-release | gawk -F= '$1 == "ID" {print $2}'
cat /etc/passwd | gawk -F: '{print $1,$7}' | cat -n
lua -e 'print(_VERSION, 21*2, math.floor(math.sqrt(144)))'
gawk -M 'BEGIN {printf "%.0f\n", 2^80}'
lua -e 'for i=1,50000 do io.write(i, string.char(10)) end' | gawk '{s+=$1} END {print NR,s}'
export ARCH_TEST=hello
dash -c 'printf "%s\n" "$ARCH_TEST"; cat /etc/passwd'
bash -c 'arr=(one two three); echo "${arr[2]}"'
if lua -e 'os.exit(49)'; then exit 16; else echo status=$?; fi
cd /usr/bin
sh -c 'pwd; cat /etc/passwd'
if echo failed > /test; then exit 1; fi
exec lua -e 'print("exec works")'
"""
EXPECTED = b"""shell=/bin/sh 5.3.20(1)-release
/
archarm
     1	root /usr/bin/bash
Lua 5.5	42	12
1208925819614629174706176
50000 1250025000
hello
root:x:0:0::/root:/usr/bin/bash
three
status=49
/usr/bin
root:x:0:0::/root:/usr/bin/bash
exec works
"""


def session(command, cwd, path, sector, script, expected, status=0):
    initial = digest(path)
    with path.open("rb") as f:
        result = invoke(command, cwd, f.fileno(), sector, script)
    if digest(path) != initial:
        raise SystemExit("Arch root changed")
    if expected is None:
        reject(result)
        return 0
    stats = re.search(rb"PASS (ext4|btrfs) unmounted, (\d+) reads, (\d+) bytes requested, (\d+) bytes available",
                      result.stderr)
    if (result.returncode != status or result.stdout != expected or not stats or
            int(stats[2]) <= 0 or not 0 < int(stats[3]) < int(stats[4]) or int(stats[4]) != 128 << 20):
        raise SystemExit(f"Unexpected Arch root result {result!r}")
    if script == SCRIPT and result.stderr.count(b"Read-only file system") != 1:
        raise SystemExit(f"Expected one write rejection {result.stderr!r}")
    if status == 126 and b"Permission denied" not in result.stderr:
        raise SystemExit(f"Expected executable rejection {result.stderr!r}")
    return int(stats[3])


def change(path, name):
    shutil.copyfile(BASE / "ext4.img", path)
    page = (ELFS / name).read_bytes()[:4096]
    with path.open("r+b") as f, mmap.mmap(f.fileno(), 0) as mapping:
        pos = mapping.find(page)
        if pos < 0 or pos % 4096 or mapping.find(page, pos + 1) != -1:
            raise SystemExit(f"Cannot identify first page of {name}")
        mapping[pos + 4095] ^= 1


def test(command):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        cwd = root / "work"
        cwd.mkdir()
        disk = root / "partition.img"
        reject(invoke(command, cwd, None))
        for kind, sector in (("ext4", 512), ("btrfs-16", 4096)):
            image = BASE / (kind + ".img")
            minimal = session(command, cwd, image, 0, b"echo ready\n", b"ready\n")
            table(image, disk, sector)
            used = session(command, cwd, disk, sector, SCRIPT, EXPECTED)
            if used <= minimal + 1000000:
                raise SystemExit("The shell read unopened application data")
            print(f"PASS Arch {kind}, shell {minimal} bytes, full pipeline {used} bytes, image unchanged")
        for name in ("bin/bash", "lib/ld-linux-aarch64.so.1", "lib/libc.so.6"):
            change(disk, name)
            session(command, cwd, disk, 0, b"echo bad\n", None)
        for name in ("bin/lua", "lib/libm.so.6"):
            change(disk, name)
            session(command, cwd, disk, 0, b"echo ready\nlua -e 'print(123)'\n", b"ready\n", 126)
        print("PASS Arch Bash, dash, cat, Lua and GNU awk in one session, changed apps and libraries refused")


if __name__ == "__main__":
    if not sys.argv[1:]:
        raise SystemExit("Missing Arch root command")
    test([str(Path(a).absolute()) if Path(a).exists() else a for a in sys.argv[1:]])
