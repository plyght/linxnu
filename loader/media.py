import argparse
import contextlib
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from elf import require
from installed import reader
from session import client_env, media_handles, root_service, selection_bytes
from storage import partition_id, snapshot

BUILD = Path(__file__).resolve().parents[1] / "build"
RELEASED = b"PASS selected child read-only, claim released\n"
TARGETS = ("bash", "niri", "quickshell", "foot")


@contextlib.contextmanager
def selected(uid):
    require(sys.platform == "darwin" and os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid(),
            "Expected an unprivileged macOS process")
    selection = snapshot(uid)
    selection_bytes(selection)
    require(selection[0] == uid and snapshot(uid) == selection, "Partition metadata changed")
    path = Path("/dev", selection[2])
    node = path.lstat()
    require(stat.S_ISBLK(node.st_mode), "Missing partition device")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        current = os.fstat(fd)
        require(stat.S_ISBLK(current.st_mode) and os.path.samestat(node, current) and
                node.st_rdev == current.st_rdev and snapshot(uid) == selection, "Partition changed on open")
        yield fd, selection
        final = path.lstat()
        require(os.path.samestat(node, final) and node.st_rdev == final.st_rdev and
                snapshot(uid) == selection, "Partition changed during inspection")
    finally:
        os.close(fd)


def summary(files):
    names = files.inventory()
    choices = [name for name in TARGETS if name in names]
    result = [f"Found {len(names)} eligible commands in /usr/bin."]
    if not choices or choices[0] != "bash":
        return result + ["No compatible Bash entry found."]
    try:
        graphs = files.programs(choices)
    except ValueError:
        return result + ["The installed command set or its dependencies need more adapter support."]
    result.append("Resolved " + ", ".join(graph[0].name for graph in graphs) + ".")
    result.append(f"Read {len(files.paths)} distinct ELF files. No installed programs were started.")
    return result


def inspect(uid):
    with selected(uid) as (fd, selection), reader(
            [BUILD / "media-inspect"], media_handles(fd, selection), RELEASED) as files:
        result = summary(files)
    return result


class DesktopMismatch(ValueError):
    pass


def check_desktop(root, cwd, errors, compositor, panel):
    for name, program, channel in (("Niri", compositor, root.compositor), ("Quickshell", panel, root.panel)):
        fd = channel.fileno()
        result = subprocess.run([*program, "--check-root-fd", str(fd)], cwd=cwd, env=client_env(),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
                                pass_fds=[fd], timeout=90)
        if result.returncode:
            raise DesktopMismatch(name + " could not verify the installed files for this build.")


@contextlib.contextmanager
def desktop_root(fd, selection, cwd, errors, *, egl=False, service=None):
    binary = BUILD / "media-root" if service is None else service
    panel = BUILD / ("root-qs-egl" if egl else "root-qs")
    with root_service([binary], media_handles(fd, selection), cwd, errors) as root:
        check_desktop(root, cwd, errors, [BUILD / "root-winit"], [panel])
        yield root


def desktop(uid, args):
    from launch import mounted_workstation, run_window
    errors = subprocess.DEVNULL
    with selected(uid) as (fd, selection), tempfile.TemporaryDirectory() as cwd, \
            desktop_root(fd, selection, cwd, errors, egl=args.qt_egl) as root:
        if args.desktop:
            with mounted_workstation(root, cwd, not args.window, errors, foot=args.foot,
                                     egl=args.qt_egl, app_egl=args.app_egl) as state:
                run_window(state)
    if args.desktop:
        return ["Read-only session closed."]
    return ["Bash, Niri and Quickshell matched this build. No installed programs were started."]


def main():
    parser = argparse.ArgumentParser(description="Read one unmounted internal Linux GPT PARTUUID from standard input")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inspect", action="store_true", help="Resolve dependencies without starting programs")
    mode.add_argument("--check-desktop", action="store_true", help="Check desktop files against this build")
    mode.add_argument("--desktop", action="store_true", help="Start a matching trusted read-only desktop")
    parser.add_argument("--window", action="store_true")
    parser.add_argument("--foot", action="store_true")
    parser.add_argument("--app-egl", action="store_true")
    parser.add_argument("--qt-egl", action="store_true")
    args = parser.parse_args()
    if (not args.desktop and (args.window or args.foot or args.app_egl)) or (args.inspect and args.qt_egl):
        parser.error("Use launch options with --desktop or --qt-egl with --check-desktop")
    try:
        uid = partition_id(sys.stdin.readline(38).removesuffix("\n"))
        result = inspect(uid) if args.inspect else desktop(uid, args)
    except DesktopMismatch as reason:
        print(reason, file=sys.stderr)
        return 1
    except PermissionError:
        print("macOS denied access. Operation stopped.", file=sys.stderr)
        return 1
    except Exception:
        print("Partition access, file verification or session failed. No results accepted.", file=sys.stderr)
        return 1
    print(*result, "The read-only operation finished and the claim was released.", sep="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
