import os
import subprocess
import sys
import tempfile
from pathlib import Path


def build():
    out = Path("build/sample.btrfs")
    out.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        image = Path(tmp) / "sample.btrfs"
        root = Path(tmp) / "root"
        subvol = root / "@"
        (subvol / "etc").mkdir(parents=True)
        (subvol / "usr/lib/linxnu").mkdir(parents=True)
        (subvol / "etc/os-release").write_bytes(b"ID=linxnu-test\n")
        marker = bytes((i * 37 + i // 4096 + 11) % 256 for i in range(65537))
        (subvol / "usr/lib/linxnu/marker").write_bytes(marker)
        for path in root.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
            os.utime(path, (1700000000, 1700000000))
        with image.open("xb") as target:
            target.truncate(128 << 20)
        subprocess.run(["mkfs.btrfs", "-q", "-s", "4096", "-n", "16384", "-d", "single",
                        "-m", "single", "--csum", "crc32c", "--rootdir", root,
                        "--subvol", "rw:@", "--compress", "zstd", image], check=True)
        if image.stat().st_size != 128 << 20:
            raise SystemExit("Unexpected sample size")
        subprocess.run(["btrfs", "check", "--readonly", "--check-data-csum", image], check=True)
        image.replace(out)


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("Usage: python3 tools/btrfs.py")
    build()
