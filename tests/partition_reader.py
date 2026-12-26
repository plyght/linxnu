import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from attached import attached, diagnostic, require
from session import client_env, media_handles, root_image, selection_bytes, selection_channel
from volumes import digest, table

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from installed import mounted, reader
from media import BUILD, RELEASED, summary

VOLUMES = ("ext4", "btrfs-16")
FIXTURE = BUILD / "fixture-inspect"
PHYSICAL = BUILD / "media-inspect"


def check_summary(files):
    result = summary(files)
    require(result == ["Found 39 eligible commands in /usr/bin.", "Resolved bash, niri, quickshell, foot.",
                       "Read 123 distinct ELF files. No installed programs were started."],
            "Unexpected command inventory or dependencies")


def offline():
    for sector in (512, 4096):
        uid = uuid4()
        valid = (uid, "disk0", "disk0s4", 2 << 40, sector, 2 << 20, 512 << 30, "ARM64 root")
        data = selection_bytes(valid)
        with selection_channel(data) as channel:
            require(not os.get_blocking(channel) and os.read(channel, 49) == data and not os.read(channel, 1),
                    "Selection is not a single bounded record")
        for index, value in enumerate((uid.hex, "disk00", "disk0", 2 << 20, 2048, 1, 43, "APFS")):
            try:
                selection_bytes((*valid[:index], value, *valid[index + 1:]))
            except ValueError:
                continue
            raise ValueError("Invalid selection accepted")
        with tempfile.TemporaryFile() as regular:
            try:
                with media_handles(regular.fileno(), valid):
                    raise AssertionError("Regular file accepted as a partition")
            except ValueError:
                pass
    require({"LINXNU_MEDIA_FD", "LINXNU_MEDIA_SELECTION"}.isdisjoint(client_env()), "Inherited storage handles")
    print("PASS bounded partition selection and invalid device rejection")


def images(command):
    require(command, "Missing inspection command")
    for kind in VOLUMES:
        path = BUILD / "desktop-roots" / (kind + ".img")
        with root_image(path) as image:
            before = digest(path)
            with mounted(command, image) as files:
                check_summary(files)
            require(digest(path) == before, "Image changed during inspection")
        print(f"PASS {kind} resolved desktop dependencies without executing installed programs")


def refused(binary, fd, selection, stage):
    with media_handles(fd, selection) as (fds, env):
        result = subprocess.run([binary], input=b"\0\0", capture_output=True, env=env, pass_fds=fds, timeout=40)
    require(result.returncode == 125 and not result.stdout and
            b"Attachment rejected at " + stage + b"\n" in result.stderr and
            RELEASED not in result.stderr and b" unmounted, " not in result.stderr,
            "Expected rejection at " + stage.decode())


def devices():
    require(sys.platform == "darwin" and os.geteuid() != 0, "Expected an unprivileged Mac runner")
    for kind in VOLUMES:
        source = BUILD / "desktop-roots" / (kind + ".img")
        require(stat.S_ISREG(source.lstat().st_mode), "Missing test root")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "test.img"
            uid = uuid4()
            table(source, path, 512, selected=uid.bytes_le)
            path.chmod(0o400)
            before = digest(path)
            with attached(path) as (parent, child, fd):
                selection = (uid, parent, child, path.stat().st_size, 512, 2 << 20, source.stat().st_size, "data")
                refused(PHYSICAL, fd, selection, b"internal media")
                refused(FIXTURE, fd, (uuid4(), *selection[1:]), b"metadata")
                refused(FIXTURE, fd, (*selection[:-1], "ARM64 root"), b"metadata")
                refused(FIXTURE, fd, (*selection[:5], (2 << 20) + 512, *selection[6:]), b"metadata")
                with reader([FIXTURE], media_handles(fd, selection), RELEASED) as files:
                    check_summary(files)
                    refused(FIXTURE, fd, selection, b"claim")
                with reader([FIXTURE], media_handles(fd, selection), RELEASED) as files:
                    require("bash" in files.inventory(), "Failed to reclaim the test volume")
            require(digest(path) == before, "Test device changed during inspection")
        print(f"PASS {kind} selected child only, wrong target and concurrent reader refused, claim reused")


if __name__ == "__main__":
    if sys.argv[1:] == ["--offline"]:
        offline()
    elif sys.argv[1:2] == ["--images"]:
        images(sys.argv[2:])
    elif sys.argv[1:] == ["--devices"]:
        try:
            devices()
        except Exception as error:
            raise SystemExit(diagnostic(error)) from None
    else:
        raise SystemExit("Expected --offline, --images with reader command, or --devices")
