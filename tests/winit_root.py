import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from niri_root import change
from volumes import digest
from winit import require, run
from window import resize

BASE = Path("build/desktop-roots")


def graphical(mode, command, path, expected):
    before = digest(path)
    with path.open("rb") as image:
        log = run(mode, command, None, image=image)
        resize([*command, "--refresh-hz", "120"], 120000, image=image)
    require(before == digest(path), "Niri modified the Linux image")
    require(b"Verified 97 Niri files on read-only Linux root" in log, "Missing file verification")
    stats = re.search(rb"PASS (ext4|btrfs) unmounted, (\d+) reads, (\d+) bytes requested, (\d+) bytes available", log)
    require(stats and stats[1] == expected.encode() and int(stats[2]) > 0 and
            49000000 < int(stats[3]) < int(stats[4]) == path.stat().st_size, "Incomplete graphical root check")
    print(f"PASS {expected} Niri desktop and keyboard, {int(stats[3])} bytes read, image unchanged")


def reject(command, disk):
    before = digest(disk)
    with disk.open("rb") as image:
        env = dict(os.environ, LINXNU_SAMPLE_FD=str(image.fileno()))
        result = subprocess.run([*command, "--config", "config.kdl"], env=env, pass_fds=[image.fileno()],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=45)
    require(digest(disk) == before and result.returncode == 125 and not result.stdout and
            b"starting version" not in result.stderr and b"Linux graphical root verification failed" in result.stderr,
            "Altered Niri reached execution or image was modified")


def main(mode, *args):
    require(mode in ("linux", "metal") and args, "Expected renderer and graphical root command")
    command = [*args[:-1], Path(args[-1]).resolve()]
    with tempfile.TemporaryDirectory() as folder:
        disk = Path(folder) / "changed.img"
        for kind in ("ext4", "btrfs-16"):
            path = BASE / (kind + ".img")
            graphical(mode, command, path, kind.split("-")[0])
            shutil.copyfile(path, disk)
            change(disk, "bin/niri")
            reject(command, disk)
            print(f"PASS {kind} altered Niri refused before application startup")


if __name__ == "__main__":
    main(*sys.argv[1:])
