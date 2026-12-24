import struct
import sys
import tempfile
from pathlib import Path

from volumes import invoke

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from catalog import ELFS, ROOT
from elf import Elf, closure
from fetch import checked

DASH = """printf 'shell=%s pid=%s\\n' "$0" "$$"
echo 'i=12' > commands
echo 'printf "square=%d\\n" "$((i*i))"' >> commands
. ./commands
if echo no > ../escape; then exit 10; fi
if echo no > /outside; then exit 11; fi
exit 21
"""

LUA = """
local s = string.rep("L", 20 * 1024 * 1024 + 1)
local f = assert(io.open("record", "wb"))
assert(f:write(s:sub(1, 3), "\\0data"))
assert(f:close())
f = assert(io.open("record", "rb"))
local r = f:read("a")
assert(f:close())
assert(r == "LLL\\0data")
assert(not io.open("../escape", "wb"))
print(_VERSION, #s, math.floor(math.sqrt(144)), math.sin(0) == 0, math.log(1) == 0, #r)
"""

AWK = '{total += $2 * $3} END {printf "%d %.2f %.2f %.0f\\n", NR, total, sqrt(144), 2^80}'


def rejected(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise SystemExit(f"Unexpected acceptance by {fn.__name__}")


def graph_checks():
    for name, count in (("cat", 3), ("lua", 4), ("dash", 5), ("gawk", 8)):
        images = closure(name)
        names = {img.name for img in images}
        if (len(names) != count or len(images) != count or images[0].name != name or
                images[1].name != "ld-linux-aarch64.so.1" or
                any(dep not in names for img in images for dep in img.needed)):
            raise SystemExit(f"Unexpected Arch dependency graph for {name}")
    rejected(closure, "../bin/cat")
    rejected(closure, "unlisted")
    path = Path("usr/bin/cat")
    data = (ROOT / path).read_bytes()
    rejected(checked, data[:-1], ELFS[path], "cat")
    rejected(Elf, "cat", data[:120])
    bad = bytearray(data)
    struct.pack_into("<H", bad, 18, 62)
    rejected(Elf, "cat", bad)
    rx = next(i for i, ph in enumerate(Elf("cat", data).ph) if ph[0] == 1)
    bad = bytearray(data)
    struct.pack_into("<I", bad, 64 + rx * 56 + 4, 7)
    rejected(Elf, "cat", bad)
    rejected(Elf, "cat", data.replace(b"libc.so.6\0", b"../bad.so\0"))
    print("PASS Arch dependencies, digest, machine, executable permission and name checks")


def programs(runner, cwd):
    def run(name, args=(), data=b"", status=0):
        command = [*runner, str(Path("build", "arch-" + name).absolute())]
        result = invoke(command, cwd, None, script=data, extra=args)
        if result.returncode != status or (cwd.parent / "escape").exists():
            raise SystemExit(f"Arch {name} failed, {result.returncode} {result.stderr!r}")
        return result

    shell = run("dash", ("-c", DASH), status=21)
    if shell.stdout != b"shell=/usr/bin/dash pid=1\nsquare=144\n" or shell.stderr.count(b"Permission denied") != 2:
        raise SystemExit(f"Unexpected Arch dash transcript {shell!r}")
    lua = run("lua", ("-e", LUA))
    if lua.stdout != b"Lua 5.5\t20971521\t12\ttrue\ttrue\t8\n" or lua.stderr:
        raise SystemExit(f"Unexpected Arch Lua result {lua!r}")
    awk = run("gawk", ("-M", AWK), b"bread 1.50 2\napple 2.50 3\n")
    if awk.stdout != b"2 10.50 12.00 1208925819614629174706176\n" or awk.stderr:
        raise SystemExit(f"Unexpected Arch gawk result {awk!r}")
    if not run("cat", ("--version",)).stdout.startswith(b"cat (GNU coreutils) 9.12\n"):
        raise SystemExit("Unexpected Arch GNU coreutils version")
    blob = bytes(range(256)) * 65 + b"\0"
    cat = run("cat", data=blob)
    if cat.stdout != blob or cat.stderr:
        raise SystemExit("Arch cat changed binary data")
    if run("cat", ("-n",), b"a\nb\n").stdout != b"     1\ta\n     2\tb\n":
        raise SystemExit("Arch cat line numbering failed")
    missing = run("cat", ("record", "commands"), status=1)
    if missing.stdout or missing.stderr.count(b"No such file or directory") != 2:
        raise SystemExit("Files persisted past process exit")
    print("PASS Arch Linux ARM dash, Lua, GNU awk with MPFR/GMP, cat and all library RELRO ranges")


if __name__ == "__main__":
    prefix = [str(Path(a).absolute()) if Path(a).exists() else a for a in sys.argv[1:]]
    graph_checks()
    with tempfile.TemporaryDirectory() as directory:
        cwd = Path(directory) / "work"
        cwd.mkdir()
        programs(prefix, cwd)
