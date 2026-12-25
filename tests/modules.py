import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from catalog import ELFS, ROOT
from elf import load
from modules import FILES, FOLDER

SCRIPT = """
package.cpath = path .. "?.so"
local peg = require "lpeg"
local number = peg.C(peg.R("09")^1)
assert(peg.match(peg.P("value=")*number, "value=793") == "793")
local lfs = require "lfs"
local f = assert(io.open("record", "w"))
assert(f:write("arm64"))
assert(f:close())
assert(lfs.attributes("record", "size") == 5)
local open = assert(package.loadlib(path .. "lpeg.so", "luaopen_lpeg"))
assert(package.loadlib(path .. "lpeg.so", "luaopen_lpeg") == open)
local fn, message, where = package.loadlib(path .. "lfs.so", "absent_symbol")
assert(not fn and where == "init" and message:find("absent_symbol"))
fn, message, where = package.loadlib(path .. "absent.so", "luaopen_lfs")
assert(not fn and where == "open")
assert(package.loadlib("libmpfr.so.6", "mpfr_get_version"))
print("modules ok")
"""


def verify(reference, runner, directory):
    root = ROOT.absolute()
    guest = Path("build/events-guest.elf" if reference else "build/events").absolute()
    path = Path("/usr/lib/lua/5.5")
    lua = Path("build/modules-lua").absolute()
    if reference:
        for key, digest in ELFS.items():
            load(ROOT / key, digest)
        for key, digest in FILES.items():
            load(FOLDER / key, digest, FOLDER, FILES)
        loader = directory / "ld-linux-aarch64.so.1"
        loader.write_bytes((root / "usr/lib" / loader.name).read_bytes())
        loader.chmod(0o700)
        runner = [*runner, loader, "--inhibit-cache", "--library-path", root / "usr/lib"]
        lua = root / "usr/bin/lua"
        path = FOLDER.absolute() / path.relative_to("/")

    def run(command, output, errors=b""):
        result = subprocess.run([*runner, *command], cwd=directory, input=b"", timeout=30, capture_output=True)
        if result.returncode or result.stdout != output or result.stderr != errors:
            raise SystemExit(f"Unexpected result {result.returncode} {result.stdout!r} {result.stderr!r}")

    program = "local path = " + json.dumps(str(path) + "/") + SCRIPT
    if not reference:
        program += 'assert(not package.loadlib("/usr/lib/lfs.so", "luaopen_lfs"))'
    run([lua, "-E", "-e", program], b"modules ok\n")
    if (directory / "record").exists() != reference:
        raise SystemExit("unexpected host filesystem access")
    print("PASS Arch Lua loaded LPeg and LuaFileSystem, resolved MPFR and rejected missing modules and symbols")
    run([guest], b"events ok\n")
    run([guest, "group"], b"")
    if not reference:
        run([guest, "display"], b"", b"display server=0 frames=1\n")
        print("PASS Linux shared frame, keymap, one-use buffers, peer isolation and mapping permissions")
        run([guest, "listener"], b"")
        print("PASS private Wayland and IPC listeners, lock lifetime, peer shutdown and cancellation")
    print("PASS repeated libm reload, nested epoll, eventfd, timerfd, signalfd, pipe and blocked worker exit")


if __name__ == "__main__":
    if sys.argv[1:2] not in (["reference"], ["hosted"]):
        raise SystemExit("Use reference|hosted [runner]")
    with tempfile.TemporaryDirectory() as tmp:
        verify(sys.argv[1] == "reference", sys.argv[2:], Path(tmp).resolve())
