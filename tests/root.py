import mmap
import re
import shutil
import sys
import tempfile
from pathlib import Path

from volumes import digest, invoke, reject, table


BASE = Path("build/roots")
SCRIPT = b"""set -e
pwd
test ! -e /volume
test ! -e /sample
test ! -e /../../volume
readlink /bin/sh
cat /etc/alpine-release
grep '^ID=' /etc/os-release
cd /usr/bin
sh -c 'cd ../../../../; pwd; cat etc/passwd | cut -d : -f1 | head -3'
pwd
sha256sum /bin/sh
awk -F: '$1=="root" {print $6,$7}' /etc/passwd
if echo changed > /etc/os-release; then exit 11; fi
if echo changed > /unexpected; then exit 12; fi
exec /bin/echo done
"""
EXPECTED = b"""/
/bin/busybox
3.22.8
ID=alpine
/
root
bin
daemon
/usr/bin
da988cc7d4ab9d83f1798f6e92cf4aa0ba5b0b8fd2bae5f1c7bd3f882a569c81  /bin/sh
/root /bin/sh
done
"""


def launch(command, cwd, disk, sector, kind=None):
    before = digest(disk)
    with disk.open("rb") as f:
        result = invoke(command, cwd, f.fileno(), sector, SCRIPT)
    if digest(disk) != before:
        raise SystemExit("Root image was modified")
    if kind is None:
        reject(result)
        return
    stats = re.search(rb"PASS (ext4|btrfs) unmounted, (\d+) reads, (\d+) bytes requested, (\d+) bytes available",
                      result.stderr)
    if (result.returncode or result.stdout != EXPECTED or result.stderr.count(b"Read-only file system") != 2
            or not stats or stats[1].decode() != kind or int(stats[2]) <= 0 or
            not 1000000 < int(stats[3]) < int(stats[4]) or int(stats[4]) != 128 << 20):
        raise SystemExit(f"Unexpected Linux root result {result!r}")
    print(f"PASS Alpine 3.22.8 on {kind}, sector={sector}, {int(stats[3])} bytes read, immutable root")


def reject_changed(command, cwd, path, name):
    shutil.copyfile(BASE / "ext4.img", path)
    data = (BASE / name).read_bytes()
    with path.open("r+b") as f, mmap.mmap(f.fileno(), 0) as mapping:
        pos = mapping.find(data[:4096])
        if pos < 0 or pos % 4096 or mapping.find(data[:4096], pos + 1) != -1:
            raise SystemExit("Cannot identify a unique first page")
        mapping[pos + 4095] ^= 1
    launch(command, cwd, path, 0)


def test(command):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        cwd = root / "work"
        cwd.mkdir()
        disk = root / "test.img"
        reject(invoke(command, cwd, None))
        for kind, sector in (("ext4", 4096), ("btrfs", 512)):
            image = BASE / (kind + ".img")
            launch(command, cwd, image, 0, kind)
            table(image, disk, sector)
            launch(command, cwd, disk, sector, kind)
        for kind in ("ext4", "btrfs"):
            launch(command, cwd, BASE / (kind + "-16.img"), 0, kind)
        launch(command, cwd, BASE / "ambiguous.img", 0)
        for name in ("musl", "busybox"):
            reject_changed(command, cwd, disk, name)
        print("PASS multiple roots, changed shell and changed interpreter rejected before launch")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Missing Linux root executable")
    test([str(Path(a).absolute()) if Path(a).exists() else a for a in sys.argv[1:]])
