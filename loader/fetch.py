import hashlib
import io
import subprocess
import sys
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from catalog import PACKAGES, ROOT, SIGNER

CACHE = Path("build/arch-packages")
MIRRORS = (
    "https://de3.mirror.archlinuxarm.org/aarch64",
    "https://mirror.math.princeton.edu/pub/archlinuxarm/aarch64",
    "https://mirrors.dotsrc.org/archlinuxarm/aarch64",
)
KEYRING = "core/archlinuxarm-keyring-20240419-2-any.pkg.tar.xz"
KEYFILE = "usr/share/pacman/keyrings/archlinuxarm.gpg"
LIMIT = 16 << 20


def checked(data, expected, name):
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("SHA-256 mismatch for " + name)
    return data


def download(work, remote, expected):
    path = CACHE / Path(remote).name
    if path.exists() or path.is_symlink():
        if path.is_symlink() or not path.is_file() or path.stat().st_size > LIMIT:
            raise ValueError("Invalid package cache entry " + path.name)
        return checked(path.read_bytes(), expected, path.name)
    tmp = work / path.name
    for mirror in MIRRORS:
        result = subprocess.run([
            "curl", "-q", "-fsSL", "--proto", "=https", "--connect-timeout", "15",
            "--max-time", "90", "--retry", "1", "--max-filesize", str(LIMIT),
            f"{mirror}/{remote}", "-o", str(tmp),
        ])
        if result.returncode == 0:
            data = checked(tmp.read_bytes(), expected, path.name)
            tmp.replace(path)
            return data
    raise ValueError("Pinned Arch Linux ARM package unavailable at all mirrors, " + remote)


def members(data, names):
    result = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|xz") as archive:
        for item in archive:
            if item.name not in names:
                continue
            if not item.isfile() or not 0 < item.size <= LIMIT or item.name in result:
                raise ValueError("Invalid archive member " + item.name)
            result[item.name] = archive.extractfile(item).read()
    if result.keys() != set(names):
        raise ValueError(f"Missing archive members {set(names) - result.keys()}")
    return result


def verify(work, package, data, signature, *, keyring="arch.gpg", signer=SIGNER, public_key=None):
    gpg = ["gpg", "--no-options", "--batch", "--no-default-keyring", "--no-auto-key-retrieve",
           "--no-autostart", "--homedir", str(work)]
    keys = work / keyring
    if package == KEYRING:
        public_key = members(data, [KEYFILE])[KEYFILE]
    if public_key is not None:
        subprocess.run([*gpg, "--dearmor", "-o", str(keys)], input=public_key, check=True)
    detached = work / "package.sig"
    detached.write_bytes(signature)
    result = subprocess.run([*gpg, "--keyring", str(keys), "--status-fd=1", "--verify", str(detached), "-"],
                            input=data, capture_output=True)
    lines = [line.split() for line in result.stdout.splitlines() if line.startswith(b"[GNUPG:] ")]
    signed = [line[2] for line in lines if len(line) > 2 and line[1] == b"VALIDSIG"]
    invalid = {b"EXPKEYSIG", b"EXPSIG", b"REVKEYSIG", b"BADSIG", b"ERRSIG"}
    if result.returncode or signed != [signer.encode()] or any(line[1] in invalid for line in lines):
        raise ValueError("Invalid package signature for " + package)
    print("Verified", package, flush=True)


def fetch(packages=PACKAGES, root=ROOT):
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        work = Path(tmp).resolve()

        def retrieve(package):
            archive, signature, *_ = packages[package]
            return download(work, package, archive), download(work, package + ".sig", signature)

        with ThreadPoolExecutor(max_workers=3) as workers:
            downloads = {key: workers.submit(retrieve, key) for key in packages}
            for key in [KEYRING, *(p for p in packages if p != KEYRING)]:
                data, signature = downloads[key].result()
                verify(work, key, data, signature)
                files = packages[key][2:]
                if not files:
                    continue
                extracted = members(data, [src for src, _, _ in files])
                for src, name, digest in files:
                    target = root / Path(src).parent / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    staged = work / "elf"
                    staged.write_bytes(checked(extracted[src], digest, src))
                    staged.replace(target)


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("Usage: python3 loader/fetch.py")
    fetch()
