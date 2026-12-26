import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from attached import attached, diagnostic, require
from launcher import check_log, check_window
from niri_root import change
from session import client_env, media_handles, root_image, selection_bytes, selection_channel, shared_root
from volumes import digest, table

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from clients import CLIENTS
from compose import BUS_CLIENTS, PROFILES, PROGRAM_ORDER, PYCONFIG, PYDOC, UTILITIES
from installed import mounted, reader
from media import BUILD, RELEASED, DesktopMismatch, check_desktop, desktop_root, summary

VOLUMES = ("ext4", "btrfs-16")
FIXTURE = BUILD / "fixture-inspect"
PHYSICAL = BUILD / "media-inspect"


def check_summary(files):
    result = summary(files)
    names = {*PROGRAM_ORDER, *PROFILES["desktop"], *UTILITIES, *BUS_CLIENTS, *CLIENTS,
             "bashbug", PYDOC.name, PYCONFIG.name}
    require(files.inventory() == tuple(sorted(names)), "Unexpected set of installed commands")
    require(result == [f"Found {len(names)} eligible commands in /usr/bin.", "Resolved bash, niri, quickshell, foot.",
                       "Read 123 distinct ELF files. No installed programs were started."],
            f"Unexpected command inventory or dependencies {result!r}")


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


def readiness(args):
    require(len(args) >= 3, "Missing desktop check binaries")
    compositor, panel, service = [[*args[:-3], Path(program).resolve()] for program in args[-3:]]
    for kind in VOLUMES:
        source = BUILD / "desktop-roots" / (kind + ".img")
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder) / "work"
            work.mkdir()
            for name in ("", "niri", "quickshell"):
                path = source
                if name:
                    path = Path(folder) / "fixture.img"
                    shutil.copyfile(source, path)
                    change(path, "bin/" + name)
                with tempfile.TemporaryFile() as errors, root_image(path) as image:
                    before = digest(path)
                    with shared_root(service, image, work, errors) as root:
                        try:
                            check_desktop(root, work, errors, compositor, panel)
                        except DesktopMismatch as error:
                            require(name and str(error).split()[0].lower() == name, "Wrong failed program")
                        else:
                            require(not name, "Accepted changed desktop program")
                    log = os.pread(errors.fileno(), 1 << 20, 0)
                    require(log.count(b" unmounted, ") == 1 and b"Launching config" not in log and
                            b"Wayland GLES renderer" not in log, "Desktop check executed a program")
                    require(bool(name) == (b"Linux graphical root verification failed" in log),
                            "Unexpected verification status")
                    require(not os.listdir(work) and digest(path) == before, "Desktop check changed files")
        print(f"PASS {kind} verified desktop files before launch and rejected changed Niri and Quickshell")


def report(code, log):
    if code:
        stage = next((value for value in ("protocol", "marker", "ancestry", "metadata", "mounts", "geometry",
                                         "identity", "claim") if f"Attachment rejected at {value}\n".encode() in log),
                     "service")
        print(f"Fixture reader exited with status {code} during {stage}", file=sys.stderr)


def window(fd, selection, kind, folder):
    from launch import mounted_workstation
    from session_config import verify
    fullscreen = kind == "btrfs-16"
    work = Path(folder) / "work"
    work.mkdir()
    with tempfile.TemporaryFile() as errors:
        with desktop_root(fd, selection, work, errors, service=BUILD / "fixture-root") as root:
            refused(FIXTURE, fd, selection, b"claim")
            verify(root)
            with mounted_workstation(root, work, fullscreen, errors, verify_drawable=True) as state:
                check_window(state, errors, fullscreen)
        log = os.pread(errors.fileno(), 1 << 20, 0)
        require(not os.listdir(work) and log.count(RELEASED) == 1 and log.count(b" unmounted, ") == 1,
                "Missing desktop shutdown or media release")
        require(log.count(b"Niri files on read-only Linux root") == 2 and
                log.count(b"Quickshell files on read-only Linux root") == 2, "Missing preflight or runtime checks")
        check_log(log, fullscreen, kind)


def devices(desktop=False):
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
                if desktop:
                    window(fd, selection, kind, folder)
                else:
                    with reader([FIXTURE], media_handles(fd, selection), RELEASED, report=report) as files:
                        check_summary(files)
                        refused(FIXTURE, fd, selection, b"claim")
                with reader([FIXTURE], media_handles(fd, selection), RELEASED, report=report) as files:
                    require("bash" in files.inventory(), "Failed to reclaim the test volume")
            require(digest(path) == before, "Test device changed during inspection")
        print(f"PASS {kind} selected child only, wrong target and concurrent reader refused, claim reused")


if __name__ == "__main__":
    if sys.argv[1:] == ["--offline"]:
        offline()
    elif sys.argv[1:2] == ["--images"]:
        images(sys.argv[2:])
    elif sys.argv[1:2] == ["--readiness"]:
        readiness(sys.argv[2:])
    elif sys.argv[1:] in (["--devices"], ["--desktop-devices"]):
        try:
            devices(sys.argv[1] == "--desktop-devices")
        except Exception as error:
            raise SystemExit(diagnostic(error)) from None
    else:
        raise SystemExit("Expected --offline, --images, --readiness, --devices or --desktop-devices")
