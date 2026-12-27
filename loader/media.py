import argparse
import contextlib
import fcntl
import hashlib
import os
import re
import signal
import stat
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from desktop_packages import (BASE_CACHE, BASE_INPUTS, BASE_LIBS, BASE_PROFILES, PROGRAMS, base_libraries,
                              cache_libraries, matching_profile, regular)
from elf import MAX_IMAGES, NAME, require
from installed import LauncherError, MissingPythonPackage, ReaderError, reader
from access import interactive, open_partition, unprivileged
from applications import X11_SUPPORT, available, extra_commands, visible_entries
from launch import MetalUnavailable, desktop_runner, metal_buffers, mounted_workstation, run_window
from session import client_env, filesystem_request, media_handles, root_service, selection_bytes, session_owner
from storage import candidates, partition_id, snapshot

BUILD = Path(__file__).resolve().parents[1] / "build"
RELEASED = b"PASS selected child read-only, claim released\n"
WRITABLE_RELEASED = b"PASS selected child read-write, flushed, closed and claim released\n"
PREPARED = b"PASS Linux read-only preflight complete\n"
LUKS_REFUSAL = "The partition has a LUKS signature. Linxnu cannot open encrypted volumes. Leave encryption in place."
UNMOUNTED = "Linux unmounted. The partition was flushed, closed and released."
RECOVERY = ("Clean shutdown could not be confirmed. Changes may already be on disk. "
            "Check the filesystem offline before reuse. See docs/storage-preflight.md.")
TARGETS = ("bash", "niri", "quickshell", "foot")
PYTHON_COMMANDS = ("python3.14", "python3.14-config", "pydoc3.14")


def select_child(uid):
    require(sys.platform == "darwin" and unprivileged(), "Expected an unprivileged macOS process")
    selection = snapshot(uid)
    selection_bytes(selection)
    require(selection[0] == uid and snapshot(uid) == selection, "Partition metadata changed")
    path = Path("/dev", selection[2])
    node = path.lstat()
    require(stat.S_ISBLK(node.st_mode), "Missing partition device")
    return selection, node


def recheck(selection, node):
    final = Path("/dev", selection[2]).lstat()
    require(os.path.samestat(node, final) and node.st_rdev == final.st_rdev and
            snapshot(selection[0]) == selection, "Partition changed during session")


@contextlib.contextmanager
def opened(selection, node, authorize, *, writable=False):
    with open_partition(selection, node, authorize, writable=writable) as fd:
        current = os.fstat(fd)
        require(stat.S_ISBLK(current.st_mode) and os.path.samestat(node, current) and
                node.st_rdev == current.st_rdev, "Partition changed on open")
        recheck(selection, node)
        yield fd


@contextlib.contextmanager
def selected(uid, *, authorize=False):
    selection, node = select_child(uid)
    with opened(selection, node, authorize) as fd:
        yield fd, selection
        recheck(selection, node)


@contextlib.contextmanager
def writable_handles(selection, node, *, authorize):
    with opened(selection, node, authorize, writable=True) as fd, media_handles(
            fd, selection, writable=True) as handles:
        yield handles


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


def luks_detected(log):
    return b"Partition rejected at LUKS signature\n" in log.splitlines(keepends=True)


def probe_report(status, output, log):
    if log.splitlines(keepends=True).count(RELEASED) != 1:
        raise DesktopMismatch("Could not confirm the partition check and release. No result accepted.")
    if status == 65 and not output:
        if luks_detected(log):
            raise DesktopMismatch(LUKS_REFUSAL)
        raise DesktopMismatch("The filesystem headers did not pass the read-only check. Leave Linux unchanged.")
    if status or output not in (b"btrfs\n", b"ext4\n") or luks_detected(log):
        raise DesktopMismatch("Unexpected partition check result. No result accepted.")
    name = "Btrfs" if output == b"btrfs\n" else "ext4"
    return [f"{name} headers matched. No filesystem was mounted.",
            "This does not verify Linux Root, desktop compatibility or safe writes."]


def probe_partition(uid, *, authorize=False):
    with selected(uid, authorize=authorize) as (fd, selection), media_handles(fd, selection) as (fds, env):
        result = subprocess.run([BUILD / "media-probe"], stdin=subprocess.DEVNULL, capture_output=True,
                                pass_fds=fds, env=env, timeout=40)
    return probe_report(result.returncode, result.stdout, result.stderr)


def inspection_status(code, log):
    if code == 125 and luks_detected(log):
        raise DesktopMismatch(LUKS_REFUSAL)


@contextlib.contextmanager
def inspection(uid, *, authorize=False, user=None):
    with selected(uid, authorize=authorize) as (fd, selection), reader(
            [BUILD / "media-inspect"], media_handles(fd, selection), RELEASED, report=inspection_status,
            user=user) as files:
        yield files


def inspect(uid, *, authorize=False):
    with inspection(uid, authorize=authorize) as files:
        return inspection_report(files)


def library_target(*, inputs=BASE_INPUTS):
    if (BASE_CACHE.parent.is_symlink() or BASE_CACHE.is_symlink() or
            (BASE_CACHE.exists() and not BASE_CACHE.is_dir())):
        raise DesktopMismatch("Expected a local build/aurora-262 directory.")
    for member, size, digest in inputs.values():
        path = BASE_CACHE / member
        if os.path.lexists(path):
            try:
                regular(path, size, digest)
            except (OSError, ValueError) as error:
                raise DesktopMismatch("Unexpected file in build/aurora-262. The cache was left unchanged.") from error


def prepare_libraries(source):
    library_target()
    with source as files:
        try:
            libraries = base_libraries(files)
        except ValueError as error:
            raise DesktopMismatch("The three installed libraries do not match the Aurora 262 build.") from error
    require(files.released, "Incomplete partition release")
    cache_libraries(libraries)
    return ["Verified libsystemd, libudev and libjpeg in build/aurora-262. No installed programs were started."]


def write_commands(commands, stem="media-selected"):
    destination = Path("build", stem + ".s")
    log = destination.with_suffix(".log")
    if destination.parent.is_symlink() or log.is_symlink():
        raise DesktopMismatch("Expected local desktop build outputs.")
    with tempfile.TemporaryDirectory(dir=destination.parent) as work:
        path = Path(work, log.name)
        with path.open("x") as output, contextlib.redirect_stdout(output):
            commands.write(destination, verbose=False)
        path.replace(log)
    return [f"Prepared {len(commands.names)} commands for this installation. No installed programs were started.",
            "Run make mac-media-selected, then use --check-desktop --selected before launch."]


def select_commands(files, limit, required, *, profile=None, linux=False, discover=False, gtk_gl=False):
    try:
        return files.select_desktop(limit, required, profile=profile, linux=linux, discover=discover, gtk_gl=gtk_gl)
    except MissingPythonPackage as error:
        raise PythonPackageRequired(str(error)) from error
    except LauncherError as error:
        raise DesktopMismatch(str(error)) from error
    except ValueError as error:
        raise DesktopMismatch("Could not prepare the requested Linux commands. "
                              "Check the program names and dependencies.") from error


def read_commands(binary, fd, selection, limit, required):
    with reader([binary], media_handles(fd, selection), RELEASED, report=inspection_status) as files:
        return select_commands(files, limit, required)


def prepare_commands(uid, args):
    with selected(uid, authorize=args.authorize_read) as (fd, selection):
        commands = read_commands(BUILD / "media-inspect", fd, selection, args.prepare_commands, args.require)
    return write_commands(commands)


def build_tools(profile, *targets):
    env = dict(os.environ, LINXNU_DESKTOP_PACKAGES=profile)
    try:
        subprocess.run(["/usr/bin/make", "-s", "-j1", *targets], check=True, stdin=subprocess.DEVNULL, env=env)
    except (OSError, subprocess.CalledProcessError) as error:
        raise DesktopMismatch("Could not build " + ", ".join(targets) + ". Check the build output.") from error


def setup_reader(args):
    if sys.platform != "darwin" or not unprivileged() or os.uname().machine != "arm64":
        raise DesktopMismatch("Setup requires a regular user in a native Apple silicon terminal.")
    print("Verifying the build inputs and compiling the read-only partition reader.", flush=True)
    command = [sys.executable, "-B", "tools/partition_inputs.py", "--for-setup"]
    if args.archives is not None:
        command.extend(["--archives", args.archives])
    elif args.kit is not None:
        command.extend(["--kit", args.kit])
    try:
        subprocess.run(command, check=True, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError) as error:
        raise DesktopMismatch("Could not verify the build inputs for this commit. No partition was opened.") from error
    if any(name in args.require for name in PYTHON_COMMANDS):
        build_tools("arch", "arch-packages")
    build_tools("arch", "mac-media-inspect")


def check_desktop_programs(files):
    from aurora import report
    from desktop_inputs import compare

    total, results = compare(files)
    profiles = [name for name, groups in results.items() if not any(groups.values())]
    if len(profiles) > 1:
        raise DesktopMismatch("Ambiguous desktop profile. Leave Linux unchanged.")
    if not profiles:
        _, lines = report(total, results)
        raise DesktopMismatch("\n".join(lines))
    return profiles[0]


def installation(source, limit, required, *, linux=False, discover=False, gtk_gl=False):
    from desktop import AURORA_INDEX, INDEXES, INDEX_PATH
    from desktop_inputs import read_pond

    with source as files:
        inventory = files.inventory()
        missing = [name for name in ("bash", *PROGRAMS) if name not in inventory]
        if missing:
            raise DesktopMismatch("Missing eligible desktop programs: " + ", ".join(missing) + ".")
        profile = check_desktop_programs(files)
        index = INDEX_PATH
        if profile == "aurora" and not os.path.lexists(index):
            index = AURORA_INDEX
        if os.path.lexists(index) and (index.is_symlink() or not index.is_file() or
                                      hashlib.sha256(index.read_bytes()).hexdigest() != INDEXES[profile]):
            raise DesktopMismatch("The build directory has a different desktop index. Use a fresh checkout.")
        libraries = None
        if profile in BASE_PROFILES:
            library_target(inputs=BASE_LIBS)
            try:
                libraries = base_libraries(files, inputs=BASE_LIBS)
            except ValueError as error:
                raise DesktopMismatch("The installed systemd libraries do not match the Aurora 262 build.") from error
        missing_python = None
        try:
            commands = select_commands(files, limit, required, profile=profile, linux=linux,
                                       discover=discover, gtk_gl=gtk_gl)
        except PythonPackageRequired as error:
            missing_python = str(error)
        else:
            shell = read_pond(files)
    require(files.released, "Incomplete partition release")
    if missing_python is not None:
        raise PythonPackageRequired(missing_python)
    return profile, libraries, commands, shell


def setup_installation(uid, args):
    def inspect_commands():
        source = inspection(uid, authorize=args.authorize_read, user=args.user if args.installed_apps else None)
        return installation(source, args.setup, args.require, discover=args.installed_apps, gtk_gl=args.gtk_gl)

    try:
        return inspect_commands()
    except PythonPackageRequired:
        if not args.require or any(name in args.require for name in PYTHON_COMMANDS):
            raise
    print("Released the partition. Preparing signed Python support before another read-only check.", flush=True)
    build_tools("arch", "arch-packages")
    return inspect_commands()


def setup_desktop(uid, args):
    from desktop import AURORA_INDEX, INDEX_PATH
    from pond import seed_shell

    profile, libraries, commands, shell = setup_installation(uid, args)
    print(f"Matched {profile}. Released the partition before building {len(commands.names)} commands.", flush=True)
    if commands.bundle.gtk_gl:
        print("Selected OpenGL ES for verified GTK 4 apps.", flush=True)
    if args.installed_apps:
        selected = sum(name in commands.names and (not terminal or "foot" in commands.names)
                       for name, terminal in commands.launchers.items())
        print(f"Selected {selected} of {len(commands.launchers)} eligible launchers. "
              "Pond checks them again at launch.", flush=True)
    if shell is not None:
        seed_shell(Path("build/pond"), shell)
        print(f"Verified {len(shell)} Pond components from the Linux installation.", flush=True)
    else:
        print("No complete matching Pond shell found. Using the pinned project components.", flush=True)
    if libraries is not None:
        cache_libraries(libraries, inputs=BASE_LIBS)
    if profile == "aurora" and not os.path.lexists(INDEX_PATH):
        os.link(AURORA_INDEX, INDEX_PATH, follow_symlinks=False)
    write_commands(commands)
    build_tools(profile, "mac-partition", "mac-media-selected")
    print("Checking Metal and verifying the Linux desktop and account read-only.", flush=True)
    with metal_buffers(True, selected=True, partition=True):
        check_tools(args)
        return desktop(uid, args)


class DesktopMismatch(ValueError):
    pass


class PythonPackageRequired(DesktopMismatch):
    pass


def choose_partition():
    def scan():
        matches = []
        for item in candidates():
            try:
                selection_bytes(item)
            except ValueError:
                continue
            matches.append(item)
        return matches

    choices = scan()
    if not choices:
        raise DesktopMismatch("No eligible unmounted internal Linux partitions found.")
    if choices != scan():
        raise DesktopMismatch("The Linux partition list changed. No partition opened.")
    print("Unmounted Linux partitions in disk order. Filesystems have not been opened.", file=sys.stderr)
    print("Boot and Root can both appear as Linux data. Choose only a Root you recognize.", file=sys.stderr)
    disks = {}
    for index, (_, disk, _, _, _, offset, length, kind) in enumerate(choices, 1):
        group = disks.setdefault(disk, len(disks) + 1)
        label = "Linux data" if kind == "data" else "Linux ARM64 root"
        print(f"  {index}) Internal disk {group}, {label}, {length / (1 << 30):,.2f} GiB, "
              f"offset {offset // 1024:,} KiB", file=sys.stderr)
    print("Enter the Root number for read-only access or press Return to cancel.", file=sys.stderr, flush=True)
    if not interactive():
        raise DesktopMismatch("Partition selection requires a foreground macOS terminal.")
    answer = sys.stdin.readline(8)
    if answer in ("", "\n"):
        raise MountCancelled("Partition selection canceled.")
    if not re.fullmatch(r"[1-9][0-9]{0,5}\n", answer) or int(answer) > len(choices):
        raise DesktopMismatch("Invalid Linux partition number. No partition opened.")
    choice = choices[int(answer) - 1]
    if choices != scan() or snapshot(choice[0]) != choice:
        raise DesktopMismatch("The Linux partition list changed. No partition opened.")
    return choice


class MountError(RuntimeError):
    pass


class MountCancelled(MountError):
    pass


class MountRecord:
    def __init__(self, uid, directory):
        self.path = directory / (hashlib.sha256(uid.bytes).hexdigest() + ".active")
        self.original = None
        if os.path.lexists(self.path):
            raise MountError("A previous writable mount is active or did not close cleanly. "
                             "Check the filesystem offline before reuse. See docs/storage-preflight.md.")

    def start(self):
        parents = []
        for directory in self.path.parents:
            if os.path.lexists(directory):
                if not stat.S_ISDIR(directory.lstat().st_mode):
                    raise MountError("Expected a directory for the local mount status.")
                break
            parents.append(directory.parent)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.path.parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise MountError("Expected a private mount status directory.")
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        try:
            self.original = os.fstat(fd)
            os.fsync(fd)
            self.sync_directory(self.path.parent)
            for parent in parents:
                self.sync_directory(parent)
            if sys.platform == "darwin":
                fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
            self.check()
        except BaseException:
            if self.original:
                self.finish()
            raise
        finally:
            os.close(fd)

    @staticmethod
    def sync_directory(directory):
        directory_fd = os.open(directory, os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    def check(self):
        if not self.original or not os.path.samestat(self.path.lstat(), self.original):
            raise MountError("The mount status changed. Check the filesystem offline.")

    def finish(self):
        self.check()
        self.path.unlink()
        self.original = None
        self.sync_directory(self.path.parent)


@contextlib.contextmanager
def session_signals():
    closing = False

    def shutdown():
        nonlocal closing
        closing = True

    def interrupt(number, frame):
        if not closing:
            shutdown()
            raise KeyboardInterrupt

    previous = {}
    try:
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            previous[number] = signal.signal(number, interrupt)
        yield shutdown
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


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


def check_desktop(root, cwd, errors, compositor, panel, *, foot=False, extra=(), x11=()):
    commands = check_commands(root)
    if foot and not commands.get("foot"):
        raise DesktopMismatch("Foot or its installed dependencies did not match this build.")
    if x11:
        for name in (*X11_SUPPORT, *x11):
            if not commands.get(name):
                client = x11[0] if name in X11_SUPPORT else name
                raise DesktopMismatch(f"Could not verify {name}. Repeat setup with --x11-app {client}.")
    if extra:
        try:
            names = available([BUILD / "media-selected-desktop"], commands, extra=extra)
            visible_entries(root.shell, names, extra)
        except ValueError as error:
            raise DesktopMismatch(str(error)) from error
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
def desktop_root(fd, selection, cwd, errors, *, egl=False, service=None, foot=False, report=None, user=None,
                 extra=(), x11=()):
    binary = BUILD / "media-root" if service is None else service
    panel = BUILD / ("root-qs-egl" if egl else "root-qs")
    with root_service([binary], media_handles(fd, selection), cwd, errors, user=user) as root:
        session_owner(root, user)
        commands = check_desktop(root, cwd, errors, [BUILD / "root-winit"], [panel], foot=foot, extra=extra, x11=x11)
        if report is not None:
            report.update(commands)
        yield root


def check_space(data, name):
    if len(data) != 120:
        raise MountError(f"Linux could not report free space for {name}.")
    available, files, free_files = struct.unpack_from("<3Q", data, 32)
    if not available:
        raise MountError(f"Linux reports no space available to your account on {name}. Free space in Linux first.")
    if files and not free_files:
        raise MountError(f"Linux reports no free inodes on {name}. Remove unneeded files in Linux first.")


def check_writable_space(channel):
    for path, name in ((b"/\0", "the root filesystem"), (b".\0", "the home filesystem")):
        fd, _ = filesystem_request(channel, 56, -100, 0o40000, body=path)
        if fd < 0:
            raise MountError(f"Linux could not open {name} to check free space.")
        try:
            status, data = filesystem_request(channel, 44, fd, limit=120)
            check_space(data if not status else b"", name)
        finally:
            filesystem_request(channel, 57, fd)


@contextlib.contextmanager
def writable_root(source, cwd, errors, user, report, record, *, egl=False, foot=False, service=None,
                  compositor=None, panel=None, on_mounted=None, extra=(), x11=()):
    def verify(probe):
        check_writable_space(probe.shell)
        commands = check_desktop(probe, cwd, errors, compositor, panel, foot=foot, extra=extra, x11=x11)
        report.update(commands)
        try:
            record.start()
        except OSError as error:
            raise MountError("Could not create and sync the local mount status. Check permissions and free space.") from error

    if service is None:
        service = [BUILD / "media-rw"]
    if compositor is None:
        compositor = [BUILD / "root-winit"]
    if panel is None:
        panel = [BUILD / ("root-qs-egl" if egl else "root-qs")]
    with root_service(service, source, cwd, errors, user=user, preflight=verify, on_mounted=on_mounted) as root:
        yield root


def completed_mount(errors):
    log = os.pread(errors.fileno(), (1 << 20) + 1, 0)
    if len(log) > 1 << 20 or log.count(PREPARED) != 1 or log.count(WRITABLE_RELEASED) != 1:
        return False
    before, _, after = log.partition(WRITABLE_RELEASED)
    return (PREPARED in before.splitlines(keepends=True) and before.endswith(b"\n") and
            re.match(rb"PASS (ext4|btrfs) unmounted, \d+ writes, (?:[3-9]|[1-9]\d+) syncs\n", after) is not None)


def preflight_failure(errors):
    log = os.pread(errors.fileno(), 65536, 0)
    if luks_detected(log):
        return LUKS_REFUSAL
    for event, reason in (
            (b"Attachment rejected at claim\n", "macOS did not grant the disk claim. Close other disk tools."),
            (b"Attachment rejected at mounts\n", "macOS could not confirm the partition was unmounted."),
            (b"Attachment rejected at ", "macOS could not verify the selected internal partition."),
            (b"Partition flush unavailable before mount\n", "macOS could not flush the partition cache."),
            (b"Linux shell or dependency verification failed\n", "Bash, /bin/sh or a library did not match this build."),
            (b"Linux account or mount verification failed\n", "Linux could not verify the account and home mount."),
            (b"FAIL Aurora first boot pending\n", "Aurora first boot is incomplete. Finish setup in Linux before writing."),
            (b"FAIL mount Linux root ", "Linux could not mount the root and home layout read-only."),
            (b"FAIL shell failed ", "Check the Linux account, home permissions and desktop files."),
            (b"Volume rejected or session failed\n", "Could not verify a clean, supported ext4 or Btrfs filesystem.")):
        if event in log:
            return reason
    return "The selected device or desktop could not be verified."


def run_desktop(root, args, cwd, report):
    with mounted_workstation(root, cwd, not args.window, subprocess.DEVNULL, terminal=args.terminal, foot=args.foot,
                             egl=args.qt_egl, sidebar=args.pond_sidebar, writable=args.read_write, clipboard=args.clipboard,
                             runner=desktop_runner(args.app_egl, args.selected, True),
                             show_apps=True, verified=report, identity=session_owner(root, args.user),
                             extra=args.extra, network=args.network, discover=args.installed_apps,
                             timing=args.timing, x11=args.x11_app, audio=args.audio, drag_out=args.drag_out,
                             drag_in=args.drag_in) as state:
        run_window(state)


def service_name(args):
    prefix = "media-selected" if args.selected else "media"
    return prefix + ("-rw" if args.read_write else "-root")


def writable_desktop(uid, args):
    record = MountRecord(uid, Path.home() / "Library/Application Support/linxnu/mounts")
    report = {}
    failure = None
    selection = None
    with session_signals() as shutdown, tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as errors:
        try:
            selection, node = select_child(uid)
            handles = writable_handles(selection, node, authorize=True)
            with writable_root(handles, cwd, errors, args.user, report, record,
                               service=[BUILD / service_name(args)], egl=args.qt_egl or args.pond_sidebar,
                               foot=args.foot, extra=args.extra, x11=args.x11_app) as root:
                try:
                    print("Linux mounted read/write. Changes go to the selected partition.", file=sys.stderr)
                    run_desktop(root, args, cwd, report)
                except (Exception, KeyboardInterrupt) as error:
                    failure = error
                finally:
                    shutdown()
        except (Exception, KeyboardInterrupt) as error:
            if record.original:
                raise MountError(RECOVERY) from error
            if isinstance(error, KeyboardInterrupt):
                raise MountCancelled("Launch canceled. Linxnu did not write to the partition.") from error
            if isinstance(error, PermissionError):
                reason = "macOS denied access or authorization was canceled."
            elif selection is None:
                reason = "Check the PARTUUID. macOS could not verify one unmounted internal Linux partition."
            elif isinstance(error, (DesktopMismatch, MountError)):
                reason = str(error)
            else:
                reason = preflight_failure(errors)
            raise MountError(f"{reason} Linxnu did not write to the partition.") from error
        try:
            if not completed_mount(errors):
                raise MountError(RECOVERY)
            recheck(selection, node)
            record.finish()
        except MountError:
            raise
        except Exception as error:
            raise MountError(RECOVERY) from error
    if isinstance(failure, KeyboardInterrupt):
        raise MountCancelled(f"Desktop interrupted. {UNMOUNTED}") from failure
    if failure is not None:
        raise MountError(f"The desktop stopped unexpectedly. {UNMOUNTED}") from failure
    return [UNMOUNTED]


def desktop(uid, args):
    if args.read_write:
        return writable_desktop(uid, args)
    report = {}
    with selected(uid, authorize=args.authorize_read) as (fd, selection), tempfile.TemporaryDirectory() as cwd, \
            tempfile.TemporaryFile() as errors:
        try:
            with desktop_root(fd, selection, cwd, errors, egl=args.qt_egl or args.pond_sidebar,
                              service=BUILD / service_name(args), foot=args.foot, report=report, user=args.user,
                              extra=args.extra, x11=args.x11_app) as root:
                if args.desktop:
                    run_desktop(root, args, cwd, report)
        except DesktopMismatch:
            raise
        except (OSError, RuntimeError, ValueError) as error:
            log = os.pread(errors.fileno(), 16384, 0)
            if not report and luks_detected(log):
                raise DesktopMismatch(LUKS_REFUSAL) from error
            if b"Linux shell or dependency verification failed\n" in log:
                raise DesktopMismatch("Bash, /bin/sh or a required library did not match this build.") from error
            if args.user and not report:
                raise DesktopMismatch("Could not verify the requested Linux account and its read-only desktop files.") from error
            raise
        log = os.pread(errors.fileno(), 1 << 20, 0)
        require(log.count(RELEASED) == 1 and log.count(b" unmounted, ") == 1, "Missing read-only release")
    if args.desktop:
        return ["Read-only session closed."]
    return report_lines(report, account=args.user is not None, required=args.require)


def report_lines(report, *, account=False, required=()):
    missing = [name for name in required if not report.get(name)]
    if missing:
        raise DesktopMismatch("Required commands did not pass the final check: " + ", ".join(missing) + ".")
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
    programs = ["media-inspect"] if args.inspect or args.aurora_libs or args.prepare_commands else [
        service_name(args), "root-winit", "root-qs-egl" if args.qt_egl or args.pond_sidebar else "root-qs"]
    if args.probe:
        programs = ["media-probe"]
    if args.desktop:
        programs.extend(["dbus-daemon", desktop_runner(args.app_egl, args.selected, True)])
        if args.clipboard:
            programs.append("pasteboard")
        if args.audio:
            programs.append("playback")
            plan = BUILD / "media-selected.log"
            if (plan.is_symlink() or not plan.is_file() or plan.stat().st_size > 1 << 20 or
                    b"Selected ALSA playback" not in plan.read_bytes().splitlines()):
                raise DesktopMismatch("No compatible ALSA playback client was prepared. "
                                      "Include --require aplay at setup or omit --audio.")
    for name in programs:
        path = BUILD / name
        if path.is_symlink() or not path.is_file() or not os.access(path, os.X_OK):
            raise DesktopMismatch(f"Prepare build/{name} before requesting partition access.")


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False,
                                     description="Read one unmounted internal Linux GPT PARTUUID from standard input")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--probe", action="store_true",
                      help="Check filesystem headers without mounting or downloading Linux build inputs")
    mode.add_argument("--inspect", action="store_true", help="Resolve dependencies without starting programs")
    mode.add_argument("--aurora-libs", action="store_true",
                      help="Verify the three pinned Aurora 262 libraries read-only and cache them after release")
    mode.add_argument("--prepare-commands", type=int, metavar="COUNT",
                      help="Prepare up to COUNT commands from the unmounted, read-only partition")
    mode.add_argument("--setup", type=int, metavar="COUNT", nargs="?", const=64,
                      help="Build Pond for this installation and check it read-only. Default 64 commands.")
    mode.add_argument("--pond", action="store_true", help="Open the prepared Pond desktop with Metal")
    mode.add_argument("--check-desktop", action="store_true", help="Check desktop files against this build")
    mode.add_argument("--desktop", action="store_true", help="Start a matching trusted desktop, read-only by default")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--archives", type=Path, metavar="DIR", help="Use local Actions ZIPs for --setup and verify online")
    inputs.add_argument("--kit", type=Path, metavar="FILE",
                        help="Use a local ZIP of pinned Linux build inputs for --setup without a GitHub Actions login")
    access = parser.add_mutually_exclusive_group()
    access.add_argument("--authorize-read", action="store_true",
                        help="Ask macOS for read-only access to the selected Linux partition")
    access.add_argument("--read-write", action="store_true",
                        help="Mount the partition read/write for this desktop. Requests macOS access if needed.")
    parser.add_argument("--choose", action="store_true",
                        help="Choose a Linux partition by number in the terminal for read-only access")
    parser.add_argument("--show-partuuid", action="store_true",
                        help="Show the verified Root PARTUUID locally after --setup --choose succeeds")
    parser.add_argument("--window", action="store_true")
    parser.add_argument("--timing", action="store_true",
                        help="With --pond, measure frame timing locally and print the results on close")
    parser.add_argument("--clipboard", action="store_true", help="Transfer plain text with Command+Shift+V or C")
    parser.add_argument("--audio", action="store_true", help="Allow supported Linux programs to play stereo audio")
    parser.add_argument("--drag-in", action="store_true", help="Copy one Finder file into the writable Linux home")
    parser.add_argument("--drag-out", action="store_true", help="Drag one file from the Linux home to Finder")
    parser.add_argument("--network", action="store_true",
                        help="With --pond, allow Linux commands and apps to make outgoing TCP connections "
                             "using the Mac network, including access to local services")
    shell = parser.add_mutually_exclusive_group()
    shell.add_argument("--terminal", action="store_true", help="Use interactive Bash in the panel with a private PTY")
    shell.add_argument("--foot", action="store_true", help="Use the installed Foot terminal")
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument("--app-egl", action="store_true")
    commands.add_argument("--selected", action="store_true", help="Use the commands built by mac-media-selected")
    parser.add_argument("--require", metavar="NAME", action="append", default=[],
                        help="Require this program for --prepare-commands or --setup. Repeat for more programs.")
    parser.add_argument("--app", metavar="NAME", action="append", default=[],
                        help="Add a prepared executable to Pond's Apps menu. Repeat for more programs.")
    parser.add_argument("--x11-app", metavar="NAME", action="append", default=[],
                        help="Prepare an X11 program and its helpers with --setup or add it to Apps with --pond. "
                             "Repeat for more programs.")
    gtk = parser.add_mutually_exclusive_group()
    gtk.add_argument("--gtk-gl", action="store_const", const=True,
                     help="Require a compatible GTK 4 app at setup. OpenGL ES is automatic for verified builds.")
    gtk.add_argument("--gtk-cpu", dest="gtk_gl", action="store_const", const=False,
                     help="Keep GTK 4 apps on software rendering at setup")
    apps_mode = parser.add_mutually_exclusive_group()
    apps_mode.add_argument("--installed-apps", action="store_const", const=True,
                           help="Find installed launchers during setup and in Pond (default).")
    apps_mode.add_argument("--no-installed-apps", dest="installed_apps", action="store_const", const=False,
                           help="Skip launcher discovery. Keep built-in choices and explicitly selected programs.")
    parser.add_argument("--terminal-app", metavar="NAME", action="append", default=[],
                        help="Add a prepared executable to Pond's Apps menu and open it in Foot.")
    parser.add_argument("--qt-egl", action="store_true")
    parser.add_argument("--metal-buffers", action="store_true",
                        help="Require Metal transfers for Quickshell and installed GLES apps before opening the partition")
    parser.add_argument("--pond-sidebar", action="store_true", help="Use the Pond sidebar and the GLES panel build")
    parser.add_argument("--user", help="Check or use the specified regular Linux account and home")
    args = parser.parse_args()
    if args.choose and args.read_write:
        parser.error("--choose is read-only. Writable launches require the exact Linux Root PARTUUID.")
    if args.show_partuuid and not (args.choose and args.setup is not None):
        parser.error("--show-partuuid requires --setup --choose")
    if args.network and not args.pond:
        parser.error("--network requires --pond")
    if args.audio and not args.pond:
        parser.error("--audio requires --pond")
    if args.drag_in and not (args.pond and args.read_write):
        parser.error("--drag-in requires --pond --read-write")
    if args.drag_out and not args.pond:
        parser.error("--drag-out requires --pond")
    if args.timing and not args.pond:
        parser.error("--timing requires --pond")
    if args.gtk_gl is not None and args.setup is None:
        parser.error("--gtk-gl and --gtk-cpu require --setup")
    if args.installed_apps is None:
        args.installed_apps = args.pond or args.setup is not None
    elif not args.pond and args.setup is None:
        flag = "--installed-apps" if args.installed_apps else "--no-installed-apps"
        parser.error(f"{flag} requires --pond or --setup")
    if (args.app or args.terminal_app) and not args.pond:
        parser.error("Use --app and --terminal-app with --pond.")
    args.x11_app = tuple(args.x11_app)
    if args.x11_app:
        if not args.pond and args.setup is None:
            parser.error("--x11-app requires --pond or --setup")
        if any(name in X11_SUPPORT for name in args.x11_app):
            parser.error("Use an X11 client name with --x11-app. Xwayland and xkbcomp are included automatically.")
    apps = (*args.app, *args.x11_app)
    extra = tuple((name, terminal) for terminal, names in ((False, apps), (True, args.terminal_app))
                  for name in names)
    if extra:
        try:
            extra_commands(extra)
        except ValueError as error:
            parser.error(str(error))
    args.extra = extra if args.pond else ()
    if args.archives is not None and args.setup is None:
        parser.error("--archives requires --setup")
    if args.kit is not None and args.setup is None:
        parser.error("--kit requires --setup")
    if args.pond or args.setup is not None:
        if not args.user or args.app_egl:
            parser.error("--setup and --pond require --user NAME and choose the installed command set automatically")
        args.desktop = args.pond
        args.selected = args.pond_sidebar = True
        args.metal_buffers = args.pond
        if args.setup is not None and args.foot and "foot" not in args.require:
            args.require.append("foot")
        if args.setup is not None and args.x11_app:
            args.require.extend(name for name in (*X11_SUPPORT, *args.x11_app) if name not in args.require)
    if args.setup is not None and (args.window or args.read_write):
        parser.error("--setup is read-only and does not open a window")
    limit = args.setup if args.setup is not None else args.prepare_commands
    if limit is not None:
        if not 1 <= limit <= MAX_IMAGES:
            parser.error(f"Use a command count from 1 to {MAX_IMAGES}")
        if (len(args.require) != len(set(args.require)) or any(not NAME.fullmatch(n) for n in args.require) or
                len(set(args.require) | {"bash"}) > limit):
            parser.error("Use unique program basenames and leave room for Bash.")
    elif args.require:
        parser.error("--require needs --prepare-commands or --setup")
    if (not args.desktop and (args.window or args.app_egl or args.metal_buffers or args.terminal or args.clipboard)) or (
            (args.probe or args.inspect or args.aurora_libs or args.prepare_commands) and (
                args.selected or args.qt_egl or args.foot or args.pond_sidebar or args.user is not None)):
        parser.error("Use --window, --terminal, --clipboard, --app-egl and --metal-buffers with --desktop or --pond. "
                     "Use account, panel and terminal options to check or start a desktop.")
    if args.user is not None and (args.user == "root" or not re.fullmatch("[a-z_][a-z_0-9-]{0,31}", args.user)):
        parser.error("Expected a non-root Linux username")
    if args.read_write and not (args.desktop and args.user):
        parser.error("--read-write requires --desktop and --user NAME")
    if args.metal_buffers:
        if not unprivileged():
            parser.error("Metal preflight requires an unprivileged process.")
        args.qt_egl = args.app_egl = True
    try:
        if (args.authorize_read or args.read_write or args.choose) and not interactive():
            parser.error("Partition authorization requires a foreground macOS terminal and a regular user account.")
        with metal_buffers(args.metal_buffers, selected=args.selected, partition=True):
            if (limit or args.aurora_libs or args.probe) and (Path.cwd() != BUILD.parent or BUILD.is_symlink()):
                raise DesktopMismatch("Run preparation from the project directory with a local build folder.")
            if args.setup:
                os.umask(0o077)
                setup_reader(args)
            else:
                if args.probe:
                    if sys.platform != "darwin" or not unprivileged() or os.uname().machine != "arm64":
                        raise DesktopMismatch("The partition check requires a regular user on Apple silicon macOS.")
                    os.umask(0o077)
                    build_tools("arch", "mac-media-probe")
                check_tools(args)
            if args.choose:
                choice = choose_partition()
                uid = choice[0]
            elif args.read_write:
                print("Experimental read/write mount. macOS may ask for access. Use only a backed-up partition "
                      "after a full Linux shutdown, with no hibernation or other disk tools running. "
                      "Enter the PARTUUID of Linux Root to continue or press Ctrl+C to stop.", file=sys.stderr)
            elif args.authorize_read and args.setup:
                print("Enter the PARTUUID of Linux Root. macOS may ask for read-only access before and after the build.",
                      file=sys.stderr)
            elif args.authorize_read:
                print("Enter the PARTUUID of Linux Root. macOS may request read-only access.", file=sys.stderr)
            elif args.setup or args.pond:
                print("Enter the PARTUUID of Linux Root for read-only access.", file=sys.stderr)
            if not args.choose:
                uid = partition_id(sys.stdin.readline(38).removesuffix("\n"))
            if args.setup:
                result = setup_desktop(uid, args)
                if args.show_partuuid:
                    if snapshot(uid) != choice or not interactive():
                        raise DesktopMismatch("Could not recheck the selected partition. PARTUUID withheld.")
                    print(f"Verified Linux Root PARTUUID (keep private) {uid}", file=sys.stderr)
            elif args.probe:
                result = probe_partition(uid, authorize=args.authorize_read)
            elif args.aurora_libs:
                result = prepare_libraries(inspection(uid, authorize=args.authorize_read))
            elif args.prepare_commands:
                result = prepare_commands(uid, args)
            else:
                result = inspect(uid, authorize=args.authorize_read) if args.inspect else desktop(uid, args)
    except (DesktopMismatch, MetalUnavailable, MountError) as reason:
        print(reason, file=sys.stderr)
        return 130 if isinstance(reason, MountCancelled) else 1
    except KeyboardInterrupt:
        print("Partition session interrupted.", file=sys.stderr)
        return 130
    except PermissionError:
        print("Partition access denied or unavailable. Operation stopped.", file=sys.stderr)
        return 1
    except Exception:
        print("Partition access, file verification or session failed. No results accepted.", file=sys.stderr)
        return 1
    if not args.read_write:
        result.append("The read-only operation finished and the claim was released.")
    print(*result, sep="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
