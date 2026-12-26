import io
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from catalog import PACKAGES
from fetch import CACHE, KEYRING, MIRRORS, checked, verify

ROOT = Path("build/desktop")
PROGRAMS = {name: Path("usr/bin", name) for name in ("niri", "quickshell")}
MANIFEST = Path(__file__).with_suffix(".json")
PIN = "2c363915cda26181b487833311f98022f61161be6db4e79dec5ded3e68e0af90"
REMOTE = re.compile(r"(core|extra|aurora)/[a-zA-Z0-9][a-zA-Z0-9_+.~:-]+-aarch64\.pkg\.tar\.xz")
MEMBER = re.compile(r"usr/(bin/(niri|quickshell)|lib/(libproxy/)?[a-zA-Z0-9]"
                    r"[a-zA-Z0-9_.+-]{0,95}\.so(\.[a-zA-Z0-9_.-]+)?)")
DIGEST = re.compile("[0-9a-f]{64}")
PROFILE = os.environ.get("LINXNU_DESKTOP_PACKAGES", "arch")
AURORA = PROFILE == "aurora"
AURORA_RELEASE = "https://github.com/aurora-silicon/alarm-aurora/releases/download/testing-20261226.3"
AURORA_REPO = "https://raw.githubusercontent.com/aurora-silicon/alarm-aurora/2757f4f54f369638af1f15d65ae035818ec5cdea"
AURORA_KEY = "keys/aurora-alarm.asc"
AURORA_FINGERPRINT = "A33623FB30665BEFAA0FFB6DE35EC749219B20F7"
AURORA_KEY_HASH = "61958de67d68a099bb73075da94b244223d811a80e65edd512403a147734236d"
AURORA_PIN = "ed280c6e35223cde50fb609fa6940cd1006d9b5c878028edb214db57f56e4b90"
IMAGE_COUNTS = {"niri": 54, "quickshell": 94 if AURORA else 95}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def member_paths(target, source):
    require(MEMBER.fullmatch(source) and MEMBER.fullmatch(target) and
            Path(source).parent == Path(target).parent, "bad member name")


def validate(packages):
    files = {}
    sources = set()
    names = set()
    compressed = expanded = 0
    for key, spec in packages.items():
        require(REMOTE.fullmatch(key) and Path(key).name not in names, "bad package path")
        names.add(Path(key).name)
        require(DIGEST.fullmatch(spec["sha256"]) and DIGEST.fullmatch(spec["signature_sha256"]),
                "invalid package digest")
        size = spec["size"]
        require(type(size) is int and 0 < size <= 32 << 20 and spec["members"], "bad package size")
        compressed += size
        for target, (source, length, digest) in spec["members"].items():
            member_paths(target, source)
            require(source not in sources and Path(target) not in files, "duplicate image")
            require(type(length) is int and 64 <= length <= 32 << 20 and DIGEST.fullmatch(digest),
                    "bad member description")
            expanded += length
            files[Path(target)] = (length, digest)
            sources.add(source)
    require(compressed <= 128 << 20 and expanded <= 256 << 20, "oversized desktop")
    require(set(PROGRAMS.values()) <= files.keys() and len(files) == 117 and len(packages) == 78,
            "incomplete desktop")
    return files


def desktop_packages():
    require(PROFILE in ("arch", "aurora"), "Use LINXNU_DESKTOP_PACKAGES=arch or aurora")
    packages = json.loads(checked(MANIFEST.read_bytes(), PIN, "desktop manifest"))
    if AURORA:
        manifest = MANIFEST.with_name("aurora_packages.json")
        additions = json.loads(checked(manifest.read_bytes(), AURORA_PIN, "Aurora manifest"))
        for key, spec in additions.items():
            original, = (k for k, item in packages.items() if item["members"].keys() == spec["members"].keys())
            require(key.startswith("aurora/") and original.startswith("extra/"), "unexpected Aurora replacement")
            del packages[original]
            packages[key] = spec
    return packages


DESKTOP = desktop_packages()
FILES = validate(DESKTOP)
ELFS = {p: digest for p, (_, digest) in FILES.items()}
ALIASES = {Path(name): Path(source) for spec in DESKTOP.values()
           for name, (source, _, _) in spec["members"].items() if name != source}


def regular(path, size, digest):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == size,
            "unexpected package or member " + path.name)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        require(os.path.samestat(info, os.fstat(fd)), "file replaced " + path.name)
        data = f.read(size + 1)
    require(len(data) == size, "wrong file size " + path.name)
    return checked(data, digest, path.name)


def read(path):
    path = Path(path)
    require(path in FILES and not any(p.is_symlink() for p in (ROOT / path).parents),
            "unknown or redirected desktop file")
    return regular(ROOT / path, *FILES[path])


def download(work, remote, size, digest, offline):
    target = CACHE / Path(remote).name
    if target.exists() or target.is_symlink():
        regular(target, size, digest)
        return target
    require(not offline, "missing cached file " + target.name)
    tmp = work / target.name
    if remote.startswith("aurora/"):
        urls = [f"{AURORA_RELEASE}/{target.name}"]
    elif remote == AURORA_KEY:
        urls = [f"{AURORA_REPO}/{remote}"]
    else:
        urls = [f"{mirror}/{remote}" for mirror in MIRRORS]
    for url in urls:
        result = subprocess.run([
            "curl", "-q", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
            "--max-redirs", "3", "--connect-timeout", "10", "--max-time", "60",
            "--retry", "1", "--retry-max-time", "60", "--max-filesize", str(size),
            "-o", str(tmp), url,
        ], capture_output=True)
        if result.returncode:
            continue
        try:
            regular(tmp, size, digest)
        except ValueError:
            continue
        tmp.replace(target)
        return target
    raise ValueError("Pinned Arch Linux ARM download unavailable, " + remote)


def pins(key):
    if key == KEYRING:
        return 5160, *PACKAGES[key][:2]
    spec = DESKTOP[key]
    return spec["size"], spec["sha256"], spec["signature_sha256"]


def retrieve(work, key, offline):
    size, digest, signature = pins(key)
    return (download(work, key, size, digest, offline),
            download(work, key + ".sig", signature_size(key), signature, offline))


def signature_size(key):
    return 119 if key.startswith("aurora/") else 566


def unpack(archive, members, stage):
    expected = {}
    links = {}
    for path, (source, length, digest) in members.items():
        member_paths(path, source)
        require(source not in expected, "duplicate source")
        expected[source] = Path(path), length, digest
        if source != path:
            links[path] = Path(source).name
    found = set()
    aliases = set()
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r|xz") as stream:
        for member in stream:
            if member.name in links:
                require(member.name not in aliases and member.issym() and member.linkname == links[member.name],
                        "invalid package library link " + member.name)
                aliases.add(member.name)
            if member.name not in expected:
                continue
            path, size, digest = expected[member.name]
            require(member.name not in found and member.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                    and not member.sparse and member.size == size, "invalid member " + member.name)
            found.add(member.name)
            data = checked(stream.extractfile(member).read(size + 1), digest, member.name)
            require(len(data) == size and data[:7] == b"\x7fELF\x02\x01\x01" and
                    data[16:20] in (b"\x02\0\xb7\0", b"\x03\0\xb7\0"), "invalid ARM64 ELF")
            target = stage / path
            require(not any((stage / parent).is_symlink() for parent in path.parents),
                    "redirected staging directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as out:
                out.write(data)
            target.chmod(0o755 if path in PROGRAMS.values() else 0o644)
    require(found == expected.keys() and aliases == links.keys(), "missing pinned package members")


def publish(stage):
    if not ROOT.is_symlink() and not ROOT.exists():
        stage.replace(ROOT)
        return
    missing = []
    for path in FILES:
        target = ROOT / path
        require(not any(p.is_symlink() for p in target.parents), "redirected output directory")
        if target.exists() or target.is_symlink():
            read(path)
        else:
            missing.append(path)
    for path in missing:
        target = ROOT / path
        target.parent.mkdir(parents=True, exist_ok=True)
        (stage / path).replace(target)


def fetch(offline=False):
    require(not any(p.is_symlink() for p in (CACHE, *CACHE.parents)), "redirected package cache")
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE) as folder:
        work = Path(folder).resolve()
        stage = work / "payload"
        stage.mkdir()

        def install(key, pair):
            size, digest, signature = pins(key)
            package = regular(pair[0], size, digest)
            detached = regular(pair[1], signature_size(key), signature)
            if key.startswith("aurora/"):
                public_key = None
                if not (work / "aurora.gpg").exists():
                    path = download(work, AURORA_KEY, 433, AURORA_KEY_HASH, offline)
                    public_key = regular(path, 433, AURORA_KEY_HASH)
                verify(work, key, package, detached, keyring="aurora.gpg", signer=AURORA_FINGERPRINT,
                       public_key=public_key)
            else:
                verify(work, key, package, detached)
            if key != KEYRING:
                unpack(package, DESKTOP[key]["members"], stage)

        install(KEYRING, retrieve(work, KEYRING, offline))
        with ThreadPoolExecutor(max_workers=4) as workers:
            jobs = {key: workers.submit(retrieve, work, key, offline) for key in DESKTOP}
            try:
                for key, job in jobs.items():
                    install(key, job.result())
            finally:
                for job in jobs.values():
                    job.cancel()
        publish(stage)
    for path in FILES:
        read(path)
    print(f"Verified {len(FILES)} ARM64 files in {ROOT} for {PROFILE}")


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--offline"]):
        raise SystemExit("Use python3 loader/desktop_packages.py [--offline]")
    fetch(bool(sys.argv[1:]))
