import os
import subprocess
import sys
import tempfile
from pathlib import Path


def build():
    epoch = 1700000000
    ident = "11111111-2222-4333-8444-555555555555"
    env = dict(os.environ, E2FSPROGS_FAKE_TIME=str(epoch))
    out = Path("build/sample.ext4")
    out.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        image = Path(tmp) / "sample.ext4"
        root = Path(tmp) / "root"
        (root / "etc").mkdir(parents=True)
        (root / "usr/lib/linxnu").mkdir(parents=True)
        (root / "etc/os-release").write_bytes(b"ID=linxnu-test\n")
        marker = bytes((i * 37 + i // 4096 + 11) % 256 for i in range(65537))
        (root / "usr/lib/linxnu/marker").write_bytes(marker)
        for path in root.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
            os.utime(path, (epoch, epoch))
        subprocess.run(["mke2fs", "-q", "-t", "ext4", "-j", "-b", "4096", "-U", ident,
                        "-E", f"hash_seed={ident},root_owner=0:0,lazy_itable_init=0,lazy_journal_init=0",
                        "-d", root, image, "4096"], env=env, check=True)
        subprocess.run(["e2fsck", "-fn", image], env=env, check=True)
        if image.stat().st_size != 16 << 20:
            raise SystemExit("Unexpected sample size")
        image.replace(out)


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("Usage: python3 tools/ext4.py")
    build()
