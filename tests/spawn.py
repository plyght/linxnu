import sys
import tempfile
from pathlib import Path

from volumes import digest, invoke

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from compose import FOLDER, arch_files, describe, include_elf, make_image, materialize
from elf import require

IMAGE = FOLDER / "spawn.img"
SCRIPT = b"set -e\nspawn-guest signal\nspawn-guest spawn\nexit 0\n"


def fixture(create):
    files = arch_files()
    guest = FOLDER / "spawn-guest.elf"
    include_elf(files, Path("usr/bin/spawn-guest"), guest.read_bytes())
    if create:
        make_image("ext4", files, IMAGE)
        describe(IMAGE, files)
    materialize(IMAGE, files)


def exercise(command):
    before = digest(IMAGE)
    with tempfile.TemporaryDirectory() as cwd, IMAGE.open("rb") as image:
        result = invoke([str(Path(arg).absolute()) if "/" in arg else arg for arg in command],
                        Path(cwd), image.fileno(), script=SCRIPT)
    require(not result.returncode and b"PASS ext4 unmounted" in result.stderr,
            f"Child lifecycle check exited {result.returncode}, {result.stderr[-300:]!r}")
    lines = result.stdout.splitlines()
    require(lines[0:2] == [b"PASS two SIGCHLD notifications, masks, identity and exit status", b"spawned Bash"] and
            b"ID=archarm" in lines and lines[-1] == b"PASS posix_spawn, ENOENT, exit 127 and no unreaped children",
            f"Unexpected Linux child output {result.stdout[:300]!r}")
    require(before == digest(IMAGE), "Changed the read-only Arch image")
    print(lines[0].decode())
    print(lines[-1].decode())


if __name__ == "__main__":
    if sys.argv[1:] in (["--create"], ["--materialize"]):
        fixture(sys.argv[1] == "--create")
    else:
        exercise(sys.argv[1:])
