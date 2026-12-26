import mmap
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from niri_root import change
from volumes import digest
from winit import require

BASE = Path("build/desktop-roots")
LOADER = Path(__file__).resolve().parents[1] / "loader"


def reject(command, disk):
    before = digest(disk)
    with disk.open("rb") as image:
        env = dict(os.environ, LINXNU_SAMPLE_FD=str(image.fileno()))
        env.pop("LINXNU_SAMPLE_GPT", None)
        result = subprocess.run([*command, "--no-color"], env=env, pass_fds=[image.fileno()],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    require(digest(disk) == before and result.returncode == 125 and not result.stdout and
            b"Launching config" not in result.stderr and b"Linux graphical root verification failed" in result.stderr,
            "Altered Quickshell reached execution or image was modified")


def check_config(command, disk, name):
    data = (LOADER / name).read_bytes()
    with disk.open("r+b") as file, mmap.mmap(file.fileno(), 0) as image:
        pos = image.find(data)
        require(pos >= 0 and image.find(data, pos + 1) == -1, f"Expected one {name}")
        image[pos] ^= 1
        image.flush()
        try:
            reject(command, disk)
        finally:
            image[pos] ^= 1
            image.flush()


def main(*args):
    require(args, "Expected graphical Quickshell root command")
    command = [*args[:-1], Path(args[-1]).resolve()]
    with tempfile.TemporaryDirectory() as folder:
        disk = Path(folder) / "changed.img"
        for kind in ("ext4", "btrfs-16"):
            source = BASE / (kind + ".img")
            shutil.copyfile(source, disk)
            if kind == "ext4":
                for name in ("shell.qml", "CommandWindow.qml"):
                    check_config(command, disk, name)
                    require(digest(disk) == digest(source), f"Could not restore disposable {name}")
                    print(f"PASS altered {name} refused before Quickshell launch")
            change(disk, "bin/quickshell")
            reject(command, disk)
            print(f"PASS {kind} altered Quickshell refused before application startup")


if __name__ == "__main__":
    main(*sys.argv[1:])
