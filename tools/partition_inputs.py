import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
REPO = "plyght/linxnu"
KIT_RUN = 52071959549
KIT_SIZE = 8464692
KIT_DIGEST = "7f5c25bb9d8ca3609f1cd5a57cd3808ce97f2d7b878c173e88023d040a3f4ca9"
KIT_ROOT = "94098d880e5bbf5f0441a601d7903ce4d468bc0e66fbc98b902328ab69807b3b"
INPUTS = {
    "darwin-assembly": ("kernel.s",),
    "root-data": ("root.s", "persistence.s"),
    "program-data": ("arch-index.json",),
    "desktop-index": ("desktop-index.json", "keymap.xkb"),
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def github(path):
    try:
        return subprocess.check_output(["gh", "api", "--hostname", "github.com", f"repos/{REPO}/actions/{path}"],
                                       stderr=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.SubprocessError):
        if path.endswith("/zip"):
            raise ValueError("Could not download a build input. Check gh access or use --archives DIR "
                             "with the four original Actions ZIPs.") from None
        raise ValueError("Could not read GitHub Actions. Check gh access to plyght/linxnu and retry.") from None


def artifacts(revision):
    require(re.fullmatch("[0-9a-f]{40}", revision), "Expected a complete Git commit")
    runs = json.loads(github(f"workflows/check.yml/runs?head_sha={revision}&status=success&branch=main&per_page=10"))
    for run in runs["workflow_runs"]:
        if (run["head_sha"] != revision or run["head_branch"] != "main" or run["conclusion"] != "success" or
                run["event"] not in ("push", "workflow_dispatch") or run["path"] != ".github/workflows/check.yml" or
                run["repository"]["full_name"] != REPO or run["head_repository"]["full_name"] != REPO):
            continue
        files = json.loads(github(f"runs/{int(run['id'])}/artifacts?per_page=100"))
        selected = {}
        for item in files["artifacts"]:
            name = item["name"]
            if name not in INPUTS or item["expired"]:
                continue
            source = item["workflow_run"]
            require(source["id"] == run["id"] and source["head_sha"] == revision and source["head_branch"] == "main"
                    and source["repository_id"] == source["head_repository_id"] == run["repository"]["id"]
                    and name not in selected and re.fullmatch("sha256:[a-f0-9]{64}", item["digest"])
                    and 0 < item["size_in_bytes"] <= 32 << 20, "Inconsistent Actions artifact metadata")
            selected[name] = item
        if selected.keys() == INPUTS.keys():
            return run["id"], selected
    raise ValueError("No successful main run with all unexpired desktop inputs for this commit. "
                     "Use a fresh full run of check.yml for this revision or build the inputs on Linux.")


def extract(data, names, folder, profile):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in names:
            if name == "desktop-index.json" and profile not in ("aurora", "auto"):
                continue
            require(archive.namelist().count(name) == 1, "Missing or duplicate build input")
            info = archive.getinfo(name)
            require(0 < info.file_size <= (32 << 20 if name.endswith(".s") else 1 << 20), "Invalid build input size")
            target = "aurora-index.json" if profile == "auto" and name == "desktop-index.json" else name
            with (folder / target).open("xb") as out:
                out.write(archive.read(info))


@contextlib.contextmanager
def staging(build):
    require(not build.is_symlink(), "Use a local build directory")
    build.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build) as work:
        folder = Path(work)
        yield folder
        pending = []
        for path in folder.iterdir():
            target = build / path.name
            if os.path.lexists(target):
                require(not target.is_symlink() and target.is_file() and target.stat().st_size == path.stat().st_size
                        and path.read_bytes() == target.read_bytes(), f"Different {target.name} in build. Use a fresh checkout.")
            else:
                pending.append((path, target))
        for path, target in pending:
            os.link(path, target)


def prepare_kit(path, build):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_size == KIT_SIZE, "Expected the original Linux setup kit ZIP")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        require(os.path.samestat(info, os.fstat(source.fileno())), "The setup kit changed while opening")
        data = source.read(KIT_SIZE + 1)
    require(len(data) == KIT_SIZE and hashlib.sha256(data).hexdigest() == KIT_DIGEST,
            "Linux setup kit does not match this source. Use the original ZIP.")
    require(hashlib.sha256((PROJECT / "lab/root.c").read_bytes()).hexdigest() == KIT_ROOT,
            "The kit uses different partition checks. Use the kit from the matching source bundle.")
    with staging(build) as folder:
        extract(data, (name for group in INPUTS.values() for name in group), folder, "auto")
    print(f"Verified the pinned Linux inputs from {REPO} run {KIT_RUN} locally.")


def prepare(revision, build, profile, archives=None):
    require(profile in ("arch", "aurora", "aurora-262", "aurora-zlib-ng", "aurora-262-zlib-ng", "auto"),
            "Unknown desktop package build")
    run, items = artifacts(revision)
    with staging(build) as folder:
        for name, item in items.items():
            if archives is None:
                data = github(f"artifacts/{int(item['id'])}/zip")
            else:
                path = archives / (name + ".zip")
                require(path.is_file() and path.stat().st_size == item["size_in_bytes"], "Missing build archive")
                data = path.read_bytes()
            require(len(data) == item["size_in_bytes"] and "sha256:" + hashlib.sha256(data).hexdigest() == item["digest"],
                    "GitHub artifact size or digest did not match")
            extract(data, INPUTS[name], folder, profile)
    print(f"Verified partition build inputs from {REPO} run {run} for {revision}.")


def main():
    parser = argparse.ArgumentParser(description="Verify the Linux build inputs for the partition desktop")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--archives", type=Path, help="Read original Actions ZIPs by artifact name and verify online")
    source.add_argument("--kit", type=Path, metavar="FILE", help="Verify the pinned Linux setup kit ZIP locally")
    parser.add_argument("--for-setup", action="store_true", help="Keep the Aurora index separate until inspection")
    args = parser.parse_args()
    if args.kit is not None and not args.for_setup:
        parser.error("--kit requires --for-setup")
    try:
        if args.kit is not None:
            prepare_kit(args.kit, PROJECT / "build")
            return 0
        revision = subprocess.check_output(["git", "rev-parse", "--verify", "HEAD"], cwd=PROJECT,
                                           text=True, timeout=10).strip()
        profile = "auto" if args.for_setup else os.environ.get("LINXNU_DESKTOP_PACKAGES", "arch")
        prepare(revision, PROJECT / "build", profile, args.archives)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    except (KeyError, TypeError, OSError, subprocess.SubprocessError, zipfile.BadZipFile):
        print("Could not verify the complete partition build inputs.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
