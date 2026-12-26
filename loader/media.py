import argparse
import contextlib
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from desktop_packages import matching_profile
from elf import require
from installed import reader
from access import interactive, open_partition, unprivileged
from launch import MetalUnavailable, metal_buffers, mounted_workstation, run_window
from session import client_env, filesystem_request, media_handles, root_service, selection_bytes, session_owner
from storage import partition_id, snapshot

BUILD = Path(__file__).resolve().parents[1] / "build"
RELEASED = b"PASS selected child read-only, claim released\n"
TARGETS = ("bash", "niri", "quickshell", "foot")


@contextlib.contextmanager
def selected(uid, *, authorize=False):
    require(sys.platform == "darwin" and unprivileged(), "Expected an unprivileged macOS process")
    selection = snapshot(uid)
    selection_bytes(selection)
    require(selection[0] == uid and snapshot(uid) == selection, "Partition metadata changed")
    path = Path("/dev", selection[2])
    node = path.lstat()
    require(stat.S_ISBLK(node.st_mode), "Missing partition device")
    with open_partition(selection, node, authorize) as fd:
        current = os.fstat(fd)
        require(stat.S_ISBLK(current.st_mode) and os.path.samestat(node, current) and
                node.st_rdev == current.st_rdev and snapshot(uid) == selection, "Partition changed on open")
        yield fd, selection
        final = path.lstat()
        require(os.path.samestat(node, final) and node.st_rdev == final.st_rdev and
                snapshot(uid) == selection, "Partition changed during inspection")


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


def inspection_report(files):
    result = summary(files)
    required = [name for name in ("bash", "niri", "quickshell") if name not in files.inventory()]
    profile = matching_profile(files)
    if profile:
        result.append(f"The six profile-specific libraries match LINXNU_DESKTOP_PACKAGES={profile}.")
    else:
        result.append("No desktop profile matches all six library files. Leave the installation unchanged.")
    if required:
        result.append("Desktop unavailable. Missing eligible commands include " + ", ".join(required) + ".")
    elif profile:
        result.append("Run the full desktop check with that build before launch.")
    return result


def inspect(uid, *, authorize=False):
    with selected(uid, authorize=authorize) as (fd, selection), reader(
            [BUILD / "media-inspect"], media_handles(fd, selection), RELEASED) as files:
        result = inspection_report(files)
    return result


class DesktopMismatch(ValueError):
    pass


def check_commands(root):
    commands = {}
    for index in range(513):
        status, data = filesystem_request(root.shell, 0x10002, index, limit=80)
        if status == 1 and not data:
            if not commands.get("bash"):
                raise DesktopMismatch("Bash or its installed dependencies did not match this build.")
            return commands
        match = re.fullmatch(rb"/usr/bin/([a-zA-Z0-9][a-zA-Z0-9_.+-]{0,62})\x00", data)
        require(status in (0, 2) and match and index < 512, "Invalid command verification reply")
        name = match[1].decode("ascii")
        require(name not in commands, "Duplicate command verification reply")
        commands[name] = status == 0
    raise ValueError("Command verification did not complete")


def check_desktop(root, cwd, errors, compositor, panel, *, foot=False):
    commands = check_commands(root)
    if foot and not commands.get("foot"):
        raise DesktopMismatch("Foot or its installed dependencies did not match this build.")
    for name, program, channel in (("Niri", compositor, root.compositor), ("Quickshell", panel, root.panel)):
        fd = channel.fileno()
        result = subprocess.run([*program, "--check-root-fd", str(fd)], cwd=cwd, env=client_env(),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                pass_fds=[fd], timeout=90)
        if errors is not None and errors != subprocess.DEVNULL:
            errors.write(result.stderr)
            errors.flush()
        if result.returncode:
            mismatch = re.search(rb"^Unmatched desktop file (/(?:usr|etc)/[a-zA-Z0-9_+./-]{1,90})$", result.stderr, re.M)
            if mismatch:
                raise DesktopMismatch(f"{name} could not verify {mismatch[1].decode('ascii')} against this build.")
            raise DesktopMismatch(name + " could not verify the installed files for this build.")
    return commands


@contextlib.contextmanager
def desktop_root(fd, selection, cwd, errors, *, egl=False, service=None, foot=False, report=None, user=None):
    binary = BUILD / "media-root" if service is None else service
    panel = BUILD / ("root-qs-egl" if egl else "root-qs")
    with root_service([binary], media_handles(fd, selection), cwd, errors, user=user) as root:
        session_owner(root, user)
        commands = check_desktop(root, cwd, errors, [BUILD / "root-winit"], [panel], foot=foot)
        if report is not None:
            report.update(commands)
        yield root


def desktop(uid, args):
    report = {}
    with selected(uid, authorize=args.authorize_read) as (fd, selection), tempfile.TemporaryDirectory() as cwd, \
            tempfile.TemporaryFile() as errors:
        try:
            with desktop_root(fd, selection, cwd, errors, egl=args.qt_egl or args.pond_sidebar,
                              foot=args.foot, report=report, user=args.user) as root:
                if args.desktop:
                    with mounted_workstation(root, cwd, not args.window, subprocess.DEVNULL, foot=args.foot,
                                             egl=args.qt_egl, app_egl=args.app_egl, sidebar=args.pond_sidebar,
                                             show_apps=True, verified=report, identity=session_owner(root, args.user)) as state:
                        run_window(state)
        except DesktopMismatch:
            raise
        except (OSError, RuntimeError, ValueError) as error:
            if b"Linux shell or dependency verification failed\n" in os.pread(errors.fileno(), 16384, 0):
                raise DesktopMismatch("Bash, /bin/sh or a required library did not match this build.") from error
            if args.user and not report:
                raise DesktopMismatch("Could not verify the requested Linux account and its read-only desktop files.") from error
            raise
        log = os.pread(errors.fileno(), 1 << 20, 0)
        require(log.count(RELEASED) == 1 and log.count(b" unmounted, ") == 1, "Missing read-only release")
    if args.desktop:
        return ["Read-only session closed."]
    return report_lines(report, account=args.user is not None)


def report_lines(report, *, account=False):
    unmatched = sorted(name for name, matched in report.items() if not matched)
    lines = ["Bash, Niri and Quickshell matched this build. No installed programs were started.",
             f"Matched {len(report) - len(unmatched)} of {len(report)} prepared commands and their required files."]
    if unmatched:
        lines.append("Commands with missing or different files include " + ", ".join(unmatched[:12]) + ".")
    if account:
        lines.append("The requested non-root Linux account and home directory were accessible.")
    lines.append("This verifies file compatibility only. Other installed programs were not checked.")
    return lines


def check_tools(args):
    programs = ["media-inspect"] if args.inspect else [
        "media-root", "root-winit", "root-qs-egl" if args.qt_egl or args.pond_sidebar else "root-qs"]
    if args.desktop:
        programs.extend(["dbus-daemon", "desktop-egl" if args.app_egl else "desktop-root"])
    for name in programs:
        path = BUILD / name
        if path.is_symlink() or not path.is_file() or not os.access(path, os.X_OK):
            raise DesktopMismatch(f"Prepare build/{name} before requesting partition access.")


def main():
    parser = argparse.ArgumentParser(description="Read one unmounted internal Linux GPT PARTUUID from standard input")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inspect", action="store_true", help="Resolve dependencies without starting programs")
    mode.add_argument("--check-desktop", action="store_true", help="Check desktop files against this build")
    mode.add_argument("--desktop", action="store_true", help="Start a matching trusted read-only desktop")
    parser.add_argument("--authorize-read", action="store_true",
                        help="Ask macOS for read-only access to the selected Linux partition")
    parser.add_argument("--window", action="store_true")
    parser.add_argument("--foot", action="store_true")
    parser.add_argument("--app-egl", action="store_true")
    parser.add_argument("--qt-egl", action="store_true")
    parser.add_argument("--metal-buffers", action="store_true",
                        help="Require Metal transfers for Quickshell and installed GLES apps before opening the partition")
    parser.add_argument("--pond-sidebar", action="store_true", help="Use the Pond sidebar and the GLES panel build")
    parser.add_argument("--user", help="Check or use the specified regular Linux account and its read-only home")
    args = parser.parse_args()
    if (not args.desktop and (args.window or args.app_egl or args.metal_buffers)) or (
            args.inspect and (args.qt_egl or args.foot or args.pond_sidebar or args.user is not None)):
        parser.error("Use --window, --app-egl and --metal-buffers with --desktop. "
                     "Use account, panel and terminal options to check or start a desktop.")
    if args.user is not None and (args.user == "root" or not re.fullmatch("[a-z_][a-z_0-9-]{0,31}", args.user)):
        parser.error("Expected a non-root Linux username")
    if args.metal_buffers:
        if not unprivileged():
            parser.error("Metal preflight requires an unprivileged process.")
        args.qt_egl = args.app_egl = True
    try:
        if args.authorize_read and not interactive():
            parser.error("--authorize-read requires a foreground macOS terminal and a regular user account.")
        with metal_buffers(args.metal_buffers):
            check_tools(args)
            if args.authorize_read:
                print("Enter the Linux partition UUID. macOS may request approval for read-only access.", file=sys.stderr)
            uid = partition_id(sys.stdin.readline(38).removesuffix("\n"))
            result = inspect(uid, authorize=args.authorize_read) if args.inspect else desktop(uid, args)
    except (DesktopMismatch, MetalUnavailable) as reason:
        print(reason, file=sys.stderr)
        return 1
    except PermissionError:
        print("Read access denied or unavailable. Operation stopped.", file=sys.stderr)
        return 1
    except Exception:
        print("Partition access, file verification or session failed. No results accepted.", file=sys.stderr)
        return 1
    print(*result, "The read-only operation finished and the claim was released.", sep="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
