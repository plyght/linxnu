import contextlib
import errno
import io
import os
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from attached import attached, diagnostic, require
from launcher import check_log, check_window
from niri_root import change
from partition_inputs import KIT_SIZE, prepare_kit
from private_bus import command_mode
from session import (account_source, client_env, launch, media_handles, root_image, selection_bytes, selection_channel,
                     session_owner, shared_root)
from volumes import digest, table

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from access import AUTHOPEN, received
from clients import CLIENTS, applications
from compose import BUS_CLIENTS, PROFILES, PROGRAM_ORDER, PYCONFIG, PYDOC, UTILITIES
from desktop_packages import (AURORA, BASE_CACHE, BASE_INPUTS, BASE_PROFILES, PROFILE, WAYLAND_SERVER, matching_profile,
                              regular)
from installed import Files, LauncherError, ReaderError, launcher_records, mounted, reader
from media import (BUILD, RELEASED, DesktopMismatch, MountCancelled, check_commands, check_desktop, check_desktop_programs,
                   choose_partition, probe_report,
                   desktop_root, inspection_report, inspection_status, installation, library_target, prepare_libraries,
                   report_lines, unprivileged)

VOLUMES = ("ext4", "btrfs-16")
FIXTURE = BUILD / "fixture-inspect"
PHYSICAL = BUILD / "media-inspect"


def commands():
    return {*PROGRAM_ORDER, *PROFILES["desktop"], *UTILITIES, *BUS_CLIENTS, *CLIENTS,
            "bashbug", PYDOC.name, PYCONFIG.name}


def check_summary(files):
    result = inspection_report(files)
    names = commands()
    require(files.inventory() == tuple(sorted(names)), "Unexpected set of installed commands")
    count = 122 if AURORA else 123
    require((WAYLAND_SERVER.name in files.paths) == (not AURORA), "Unexpected Wayland server dependency")
    require(result == [f"Found {len(names)} eligible commands in /usr/bin.", "Resolved bash, niri, quickshell, foot.",
                       f"Read {count} distinct ELF files. No installed programs were started.",
                       f"The six profile-specific libraries match LINXNU_DESKTOP_PACKAGES={PROFILE}.",
                       "Run the full desktop check with that build before launch."],
            f"Unexpected command inventory or dependencies {result!r}")


def check_handoff():
    with tempfile.NamedTemporaryFile() as chosen, tempfile.NamedTemporaryFile() as other:
        chosen.write(b"selected")
        chosen.flush()
        expected = os.fstat(chosen.fileno())
        with open(chosen.name, "rb") as source, open(other.name, "rb") as wrong:
            valid = source.fileno()
            for files in ((), (wrong.fileno(),), (chosen.fileno(),), (valid, valid), (valid,)):
                sender, channel = socket.socketpair()
                with sender, channel:
                    if files:
                        socket.send_fds(sender, [b"\0"], files)
                    else:
                        sender.sendall(b"\0")
                    sender.shutdown(socket.SHUT_WR)
                    try:
                        with received(channel, expected) as fd:
                            if files != (valid,):
                                raise AssertionError("Accepted an invalid read-only handoff")
                            require(not os.get_inheritable(fd) and os.pread(fd, 8, 0) == b"selected",
                                    "Incorrect or inheritable read-only descriptor")
                    except ValueError:
                        if files == (valid,):
                            raise
                        continue
                    try:
                        os.fstat(fd)
                    except OSError as error:
                        require(error.errno == errno.EBADF, "Unexpected descriptor error")
                    else:
                        raise AssertionError("Received descriptor left open")
    print("PASS accepted one read-only file and refused missing, different, writable or extra descriptors")
    command = [sys.executable, "-B", BUILD.parent / "loader/media.py", "--inspect", "--authorize-read"]
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    require(result.returncode == 2 and not result.stdout and b"foreground macOS terminal" in result.stderr,
            "Noninteractive read authorization accepted")
    if sys.platform == "darwin":
        print("macOS authopen executable available" if os.access(AUTHOPEN, os.X_OK) else "macOS authopen unavailable")


def check_library_cache():
    command = [sys.executable, "-B", BUILD.parent / "loader/media.py", "--aurora-libs"]
    for options in (("--inspect",), ("--prepare-commands", "4"), ("--check-desktop",), ("--desktop",),
                    ("--read-write",), ("--selected",), ("--require", "cat"), ("--user", "linxnu"),
                    ("--pond-sidebar",), ("--foot",), ("root.img",)):
        result = subprocess.run([*command, *options], stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        require(result.returncode == 2 and not result.stdout, "Unexpected Aurora library options accepted")

    def refused_target():
        try:
            library_target()
        except DesktopMismatch:
            return
        raise AssertionError("Unexpected Aurora cache target accepted")

    with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as cleanup:
        cleanup.callback(os.chdir, Path.cwd())
        os.chdir(folder)
        destination = Path("other")
        destination.mkdir()
        BASE_CACHE.parent.symlink_to(destination.resolve())
        refused_target()
        BASE_CACHE.parent.unlink()
        BASE_CACHE.parent.mkdir()
        BASE_CACHE.symlink_to(destination.resolve())
        refused_target()
        BASE_CACHE.unlink()
        BASE_CACHE.mkdir()
        library_target()
        for name, size, _ in BASE_INPUTS.values():
            member = BASE_CACHE / name
            member.symlink_to((destination / name).absolute())
            refused_target()
            member.unlink()
            member.write_bytes(bytes(size))
            refused_target()
            require(member.read_bytes() == bytes(size), "Changed an existing cache entry")
            member.unlink()
        require(not list(destination.iterdir()), "Library cache followed a link")
    print("PASS Aurora library preparation rejected incompatible options, redirects and wrong library contents")


def check_setup_kit():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        build = root / "build"
        kit = root / "input.zip"
        with kit.open("xb") as output:
            output.truncate(KIT_SIZE)
        link = root / "redirect"
        link.symlink_to(kit)
        pipe = root / "pipe"
        os.mkfifo(pipe)
        for path in (link, pipe, kit):
            try:
                prepare_kit(path, build)
            except ValueError:
                require(not build.exists(), "Unverified setup kit reached staging")
            else:
                raise AssertionError("Accepted a redirected, non-regular or unverified setup kit")
    print("PASS rejected redirected, non-regular and wrong-digest setup kits before staging")


def check_graphics_profiles():
    from desktop_inputs import LINK_PROFILES, compare, graphics

    profiles = graphics()
    paths = sorted(profiles["arch"])

    def packet(name):
        result = bytearray()
        for path in paths:
            checksum, target = profiles[name][path]
            links = [profiles[profile][path][1] for profile in LINK_PROFILES]
            result.append(links.index(target) + 1 if target else 0)
            result.extend(bytes.fromhex(checksum))
        return result

    def inspect(records, check=check_desktop_programs):
        peer, client = socket.socketpair()
        with peer, client:
            peer.sendall(struct.pack("<q", len(records)) + records)
            return check(Files(client))

    for name in profiles:
        require(inspect(packet(name)) == name, f"Wrong profile for {name} graphics inputs")
    name = "aurora-262-zlib-ng"
    mixed = packet(name)
    offset = 33 * paths.index(Path("usr/lib/libudev.so.1"))
    mixed[offset:offset + 33] = packet("aurora-zlib-ng")[offset:offset + 33]
    wrong = packet(name)
    library = Path("usr/lib/libz.so.1")
    offset = 33 * paths.index(library)
    wrong[offset] = 2
    for data in (mixed, wrong):
        try:
            inspect(data)
        except DesktopMismatch:
            continue
        raise AssertionError("Accepted mixed systemd libraries or a mismatched zlib link")
    for code, reason in ((4, "Missing"), (5, "Could not verify")):
        wrong[offset] = code
        total, results = inspect(wrong, compare)
        require(total == 184 and results[name][reason] == [library], "Misidentified an unavailable graphics file")
    wrong[offset] = 6
    try:
        inspect(wrong)
    except ReaderError:
        pass
    else:
        raise AssertionError("Accepted an unknown graphics status")
    print(f"PASS identified all {len(profiles)} pinned desktop profiles from their graphics fingerprints")


def check_python_setup():
    from types import SimpleNamespace
    from installed import MissingPythonPackage
    from media import setup_installation

    uid = uuid4()
    selected = object()
    missing = MissingPythonPackage("Missing signed Python package")

    def attempt(outcomes, expected, *, released=True, required=("myscript",), failure=None, discover=True):
        events = []
        args = SimpleNamespace(authorize_read=True, setup=64, require=required, installed_apps=discover,
                               gtk_gl=None, user="linxnu")

        @contextlib.contextmanager
        def inspect(chosen, *, authorize, user=None):
            require(chosen == uid and authorize, "Changed partition selection or read authorization")
            require(user == ("linxnu" if discover else None), "Changed account during setup discovery")
            files = Files(None)
            files.names = ("bash", "niri", "quickshell", *required)
            events.append("open")
            try:
                yield files
            finally:
                events.append("close")
            files.released = released
            if released:
                events.append("verified")

        def prepare(profile, target):
            require((profile, target) == ("arch", "arch-packages"), "Unexpected setup build")
            events.append("prepare")

        with patch("media.inspection", inspect), patch("media.build_tools", prepare), \
                patch("media.check_desktop_programs", return_value="arch"), patch("desktop.INDEX_PATH", index), \
                patch.object(Files, "select_desktop", side_effect=outcomes) as select, \
                patch("desktop_inputs.read_pond", return_value=None) as pond, contextlib.redirect_stdout(io.StringIO()):
            try:
                result = setup_installation(uid, args)
            except ValueError as error:
                require(failure and failure in str(error), f"Unexpected setup error {error}")
            else:
                require(not failure and result == ("arch", None, selected, None), "Unexpected Python setup result")
            require(events == expected and pond.call_count == int(not failure), f"Wrong setup sequence {events}")
            options = dict(profile="arch", linux=False, discover=discover, gtk_gl=None)
            for call in select.call_args_list:
                require(call.args == (64, required) and call.kwargs == options, "Changed desktop selection during setup")

    with tempfile.TemporaryDirectory() as folder:
        index = Path(folder, "desktop-index")
        once = ["open", "close", "verified"]
        retry = [*once, "prepare", *once]
        attempt([selected], once)
        attempt([missing, selected], retry)
        attempt([missing, selected], retry, discover=False)
        attempt([missing, missing], retry, failure=str(missing))
        attempt([missing], ["open", "close"], released=False, failure="Incomplete partition release")
        attempt([ValueError("unrelated")], ["open", "close"], failure="Could not prepare")
        attempt([missing], once, required=("python3.14",), failure=str(missing))
        attempt([missing], once, required=(), failure=str(missing))
    print("PASS missing required Python support retries once after verified release and a fresh read-only claim")


def check_gtk_selection():
    import hashlib
    from types import SimpleNamespace
    import gtk_egl
    from installed import Bundle
    from media import main, select_commands

    for flags, mode, count, discover in (((), None, 64, True), (("--gtk-gl", "--installed-apps"), True, 64, True),
                                          (("12", "--gtk-cpu", "--no-installed-apps"), False, 12, False)):
        argv = ["media.py", "--user", "linxnu", "--setup", *flags]
        with patch.object(sys, "argv", argv), patch("media.os.umask"), contextlib.redirect_stderr(io.StringIO()), \
                patch("media.setup_reader", side_effect=DesktopMismatch("stop")) as setup:
            require(main() == 1 and setup.call_args.args[0].gtk_gl is mode, "Wrong setup GTK selection")
            args = setup.call_args.args[0]
            require(args.setup == count and args.installed_apps is discover, "Wrong desktop discovery or command limit")

    files = Files(None)
    files.names = ("bash", "app")
    names = (*files.names, "libc.so.6", *gtk_egl.BUILDS)
    objects = [SimpleNamespace(elf=SimpleNamespace(name=name, data=name.encode(), needed=()), refs={})
               for name in names]
    pins = {name: hashlib.sha256(name.encode()).hexdigest() for name in gtk_egl.BUILDS}

    def select(**options):
        bundle = Bundle(True)
        bundle.objects = objects
        bundle.programs = [[2, 0, 0, 0, 0, 2], [len(names) - 1, 0, 0, 0, *range(1, len(names))]]
        with patch.object(files, "select", return_value=(bundle, {})):
            return select_commands(files, 2, (), **options)

    def rejected(mode, flag):
        try:
            select(gtk_gl=mode)
        except DesktopMismatch as error:
            require(flag in str(error), "Missing GTK recovery option")
        else:
            raise AssertionError("Accepted an incompatible GTK request")

    with patch.dict(gtk_egl.BUILDS, pins), patch("egl_client.bootstrap"), patch("gtk_egl.prepare") as prepare:
        require(not select().egl and not select(gtk_gl=False).egl and not prepare.called, "Unexpected GTK adapter")
        for mode in (None, True):
            selected = select(gtk_gl=mode)
            require(selected.egl and selected.bundle.gtk_gl, "Skipped verified GTK app")
        require(prepare.call_count == 2, "Skipped GTK preflight")
        prepare.side_effect = ValueError("invalid graphics dispatch")
        rejected(None, "--gtk-cpu")
        objects[-1].elf.data += b"x"
        require(not select(gtk_gl=None).egl, "Accepted unverified GTK library")
        rejected(True, "--gtk-gl")
    print("PASS automatic GTK 4 selection, explicit renderer choices and graphics preparation failures")


def check_shell_records():
    from desktop_inputs import read_pond

    sample = b"\x01\x00x" * 40
    for size, body in ((0, b""), (-13, b""), (len(sample), sample), (-2, b""), (196609, b""),
                       (1, b"\x01"), (2, b"\0\0"), (3, b"\x02\0x"), (len(sample) + 1, sample + b"x")):
        peer, client = socket.socketpair()
        with peer, client:
            peer.sendall(struct.pack("<q", size) + body)
            peer.shutdown(socket.SHUT_WR)
            try:
                result = read_pond(Files(client))
            except ReaderError:
                require(size not in (0, -13, len(sample)), "Unexpected rejection of an optional Pond shell")
            else:
                require(result is None and size in (0, -13, len(sample)), "Accepted unverified Pond data")
    print("PASS refused invalid Pond replies and ignored missing or unverified shell resources")


def check_picker():
    boot = (uuid4(), "disk0", "disk0s2", 2 << 40, 4096, 2 << 20, 1 << 30, "data")
    root = (uuid4(), "disk0", "disk0s3", 2 << 40, 4096, (1 << 30) + (2 << 20), 512 << 30, "data")
    pair = (boot, root)

    def pick(answer, scans):
        prompt = io.StringIO()
        with patch("media.candidates", side_effect=scans), patch("media.interactive", return_value=True), \
                patch("media.snapshot", return_value=root), patch.object(sys, "stdin", io.StringIO(answer)), \
                contextlib.redirect_stderr(prompt):
            result = choose_partition()
        lines = prompt.getvalue()
        require("1.00 GiB" in lines and "512.00 GiB" in lines and "disk0" not in lines and
                all(str(item[0]) not in lines for item in pair), "Picker disclosed an identifier or omitted sizes")
        return result

    require(pick("2\n", [pair] * 3) == root, "Picker did not preserve Linux Root selection")
    for answer, scans in (("1\n", [()]), ("1\n", [pair, pair[::-1]]), ("2\n", [pair, pair, (boot,)]),
                          *((text, [pair] * 3) for text in ("", "\n", "0\n", "02\n", "3\n", "2", "2x\n", "1\x00\n"))):
        try:
            pick(answer, scans)
        except (DesktopMismatch, MountCancelled):
            continue
        raise AssertionError("Accepted an ambiguous partition selection")
    print("PASS numbered read-only Root selection, hidden identifiers and refusal of changed layouts")


def offline():
    check_picker()
    event = b"Partition rejected at LUKS signature\n"
    for value in (b"ext4", b"btrfs"):
        lines = probe_report(0, value + b"\n", RELEASED)
        require(value.decode() in lines[0].lower() and "mounted" in lines[0], "Missing filesystem probe")
    for code, output, log in ((0, b"btrfs\n", b""), (0, b"ext4\n", RELEASED * 2),
                              (0, b"btrfs\n", b"prefix " + RELEASED),
                              (0, b"ext4\n", event + RELEASED), (125, b"", b""),
                              (65, b"", RELEASED), (65, b"", event + RELEASED),
                              (0, b"private\n", RELEASED), (1, b"ext4\n", RELEASED)):
        try:
            probe_report(code, output, log)
        except DesktopMismatch as error:
            require("private" not in str(error) and ("LUKS" in str(error)) == (code == 65 and event in log),
                    "Ambiguous or unredacted probe diagnosis")
        else:
            raise AssertionError("Accepted a failed probe or an unconfirmed claim release")
    print("PASS read-only header check accepts only known filesystems after confirmed release")
    check_graphics_profiles()
    check_gtk_selection()
    check_shell_records()
    check_handoff()
    check_library_cache()
    check_setup_kit()
    check_python_setup()
    inspection_status(125, b"unrelated " + event)
    inspection_status(125, event[:-1])
    inspection_status(0, RELEASED)
    try:
        inspection_status(125, b"private identifier\n" + event + b"Volume rejected or session failed\n")
    except DesktopMismatch as error:
        require("LUKS" in str(error) and "private" not in str(error), "Incorrect inspection message")
    else:
        raise AssertionError("Missing encrypted partition diagnostic")
    print("PASS inspection reports a LUKS signature without printing disk details")
    record = b"\x03\x01\x00appX"
    require(launcher_records(record) == {"app": b"X"} and launcher_records(b"") == {},
            "Lost an installed launcher record")
    stem = b"org.gnome.Nautilus"
    large = struct.pack("<BH", len(stem), 32768) + stem + bytes(32768)
    require(launcher_records(large + record) == {stem.decode(): bytes(32768), "app": b"X"},
            "Lost an extended desktop entry or the following record")
    for data in (record[:1], record[:4], record[:-1], record * 2, b"\0\0\0", b"\1\0\0\xff",
                 b"\3\0\0a/b", b"\1\1\x40a" + bytes(16385), struct.pack("<BH", len(stem), 32769) + stem + bytes(32769)):
        try:
            launcher_records(data)
        except ReaderError:
            continue
        raise AssertionError("Invalid launcher inventory was accepted")
    for report in ({"bash": True}, {"bash": True, "cat": False}):
        try:
            report_lines(report, required=("cat",))
        except DesktopMismatch as error:
            require("cat" in str(error), "Missing required command in final setup report")
        else:
            raise AssertionError("Setup accepted a missing or changed required program")
    report_lines({"bash": True, "cat": True, "foot": False}, required=("cat",))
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
            with selection_channel(data) as channel:
                handles = [regular.fileno(), channel]
                env = {"LINXNU_MEDIA_FD": str(regular.fileno()), "LINXNU_MEDIA_SELECTION": str(channel)}
                require(not account_source(handles, env), "Account check accepted a regular file as a partition")
            try:
                with media_handles(regular.fileno(), valid):
                    raise AssertionError("Regular file accepted as a partition")
            except ValueError:
                pass
    require({"LINXNU_MEDIA_FD", "LINXNU_MEDIA_SELECTION"}.isdisjoint(client_env()), "Inherited storage handles")
    print("PASS bounded partition selection and invalid device rejection")
    command = [sys.executable, "-B", BUILD.parent / "loader/media.py", "--metal-buffers"]
    for option in ("--read-write", "--desktop", "--metal-buffers", "--show-partuuid"):
        result = subprocess.run([*command[:-1], "--probe", option], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10)
        require(result.returncode == 2, "Accepted an incompatible partition probe option")
    for flag in ("--n", "--net", "--read-w", "--authorize-r", "--clip", "--installed", "--cho", "--show-part"):
        result = subprocess.run([*command[:-1], "--pond", "--user", "linxnu", flag], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10)
        require(result.returncode == 2 and b"unrecognized arguments" in result.stderr,
                f"Accepted an abbreviated permission flag {flag}")
    for options, why in ((("--choose", "--read-write"), b"--choose is read-only"),
                         (("--show-partuuid",), b"--show-partuuid requires --setup --choose"),
                         (("--choose",), b"foreground macOS terminal")):
        result = subprocess.run([*command[:-1], "--pond", "--user", "linxnu", *options],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        require(result.returncode == 2 and why in result.stderr, "Unexpected numbered selection access")
    result = subprocess.run([*command[:-1], "--desktop", "--installed-apps"], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=10)
    require(result.returncode == 2 and b"--installed-apps requires --pond" in result.stderr,
            "Installed programs listed outside Pond setup or launch")
    result = subprocess.run([*command[:-1], "--setup", "--installed-apps"], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=10)
    require(result.returncode == 2 and b"require --user NAME" in result.stderr,
            "Automatic selection skipped the account requirement")
    result = subprocess.run([*command[:-1], "--setup", "5", "--user", "linxnu", "--authorize-read",
                             "--x11-app", "xeyes", "--x11-app", "xclock", "--require", "xeyes", "--require", "Xwayland"],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    require(result.returncode == 2 and b"foreground macOS terminal" in result.stderr,
            "Repeated X11 preparation failed to share its helpers or skipped read authorization")
    for options in (("--inspect",), ("--setup", "--user", "linxnu"), ("--desktop",), ("--check-desktop",),
                    ("--prepare-commands", "24"), ("--aurora-libs",)):
        if options[0] != "--setup":
            result = subprocess.run([*command[:-1], *options, "--x11-app", "xeyes"], stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=10)
            require(result.returncode == 2 and b"--x11-app requires --pond or --setup" in result.stderr,
                    "X11 app accepted outside Pond setup or launch")
        result = subprocess.run([*command[:-1], *options, "--timing"], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10)
        require(result.returncode == 2 and b"--timing requires --pond" in result.stderr,
                "Frame measurements accepted outside a Pond launch")
        result = subprocess.run([*command[:-1], *options, "--network"], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10)
        require(result.returncode == 2 and b"--network requires --pond" in result.stderr,
                "Network option accepted outside a Pond launch")
        result = subprocess.run([*command[:-1], *options, "--audio"], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10)
        require(result.returncode == 2 and b"--audio requires --pond" in result.stderr,
                "Audio playback accepted outside a Pond launch")
        result = subprocess.run([*command[:-1], *options, "--drag-out"], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10)
        require(result.returncode == 2 and b"--drag-out requires --pond" in result.stderr,
                "File sharing accepted outside a Pond launch")
    require(command_mode(has_desktop=False) == command_mode(has_desktop=False, network=True) == "--bus-requests" and
            command_mode(has_desktop=True) == command_mode(has_desktop=True, network=False) == "--desktop-requests" and
            command_mode(has_desktop=True, network=True) == "--network-requests", "Unexpected command network access")
    print("PASS outgoing TCP requires an explicit Pond launch and a desktop command")
    for mode in ("--inspect", "--check-desktop"):
        result = subprocess.run([*command, mode], stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        require(result.returncode == 2 and b"--metal-buffers with --desktop" in result.stderr,
                "Metal option accepted outside a desktop launch")
    status, reason = ((1, b"Metal buffers require macOS") if unprivileged() else
                      (2, b"Metal preflight requires an unprivileged process"))
    for options in (("--metal-buffers", "--desktop", "--pond-sidebar"), ("--pond", "--user", "linxnu"),
                    ("--pond", "--user", "linxnu", "--x11-app", "xeyes", "--app", "launcher"),
                    ("--pond", "--user", "linxnu", "--network")):
        result = subprocess.run([*command[:-1], *options], env=dict(client_env(), LINXNU_METAL_SHM="cpu"),
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        require(result.returncode == status and not result.stdout and reason in result.stderr,
                "Unavailable Metal transfers did not stop launch before partition input")
    print("PASS Metal preflight stops before partition input when transfers are unavailable")


def install_shell(folder, edits):
    import pond

    prefix = Path("/usr/share/pond-interface")
    sources = {}
    for index, name in enumerate(pond.SHELL_FILES):
        data = regular(Path(os.environ["POND_SOURCE"]) / name, *pond.FILES[name])
        sources[name] = data
        (Path(folder) / f"pond{index}").write_bytes(data)
    directories = {parent for name in sources for parent in (prefix / name).parents
                   if parent.is_relative_to(prefix)}
    edits.extend(("set_inode_field / uid 0", "set_inode_field / mode 040755"))
    for path in sorted(directories):
        edits.extend((f"mkdir {path}", f"set_inode_field {path} uid 0", f"set_inode_field {path} mode 040755"))
    for index, name in enumerate(sources):
        path = prefix / name
        edits.extend((f"write pond{index} {path}", f"set_inode_field {path} uid 0", f"set_inode_field {path} mode 0100644"))
    return sources


def edit_fixture(path, *edits):
    subprocess.run(["debugfs", "-w", "-f", "-", path.name], input=("\n".join(edits) + "\n").encode(),
                   cwd=path.parent, capture_output=True, check=True, timeout=30)
    return digest(path)


def personal_launchers(command, path, system):
    home = "/home/linxnu"
    passwd = path.parent / "passwd"
    accounts = "root:x:0:0::/root:/usr/bin/bash\nlinxnu:!:1100:1101::/home/linxnu:/usr/bin/bash\n"
    passwd.write_text(accounts)
    replace = ("rm /etc/passwd", "write passwd /etc/passwd", "set_inode_field /etc/passwd uid 0",
               "set_inode_field /etc/passwd gid 0", "set_inode_field /etc/passwd mode 0100644")
    edits = [*replace, "mkdir /home", f"mkdir {home}",
             f"set_inode_field {home} uid 1100", f"set_inode_field {home} gid 1101",
             f"set_inode_field {home} mode 040700"]
    for directory in ("/", "/etc", "/home"):
        edits.extend((f"set_inode_field {directory} uid 0", f"set_inode_field {directory} mode 040755"))
    before = edit_fixture(path, *edits)
    with root_image(path) as image, mounted(command, image, user="linxnu") as files:
        require(files.launchers() == system, "Missing personal directory changed system launchers")
    require(files.released and digest(path) == before, "Checking an empty home changed the mounted root")

    desktop = f"{home}/.local/share/applications"
    edits = []
    for directory in (f"{home}/.local", f"{home}/.local/share", desktop):
        edits.extend((f"mkdir {directory}", f"set_inode_field {directory} uid 1100",
                      f"set_inode_field {directory} gid 1101", f"set_inode_field {directory} mode 040700"))
    for name, entry, owner in (("org.weston.Client.desktop", "weston-simple-shm\nHidden=true", 1100),
                               ("mg.desktop", "mg\nTerminal=true", 1102),
                               ("org.local.Preview.desktop", "/usr/bin/head\nTerminal=true", 1100),
                               ("identity", "id", 1100)):
        (path.parent / name).write_text(f"[Desktop Entry]\nType=Application\nName=Local\nExec={entry}\n")
        dest = f"{desktop}/{name}"
        edits.extend((f"write {name} {dest}", f"set_inode_field {dest} uid {owner}",
                      f"set_inode_field {dest} mode 0100644"))
    edits.append(f"symlink {desktop}/id.desktop identity")
    before = edit_fixture(path, *edits)
    with root_image(path) as image, mounted(command, image) as files:
        require(files.launchers() == system, "Read personal launchers without a selected account")
    require(files.released, "System launcher inspection did not release the image")
    with root_image(path) as image, mounted(command, image, user="linxnu") as files:
        prepared = files.select_desktop(4, ("cat",), linux=True, profile=PROFILE, discover=True)
        require(prepared.launchers == {"head": True} and set(prepared.names) == {"bash", "cat", "foot", "head"},
                "Personal alias, hidden ID, foreign owner or symlink changed launcher selection")
    require(files.released and digest(path) == before, "Personal launcher selection changed the mounted root")

    passwd.write_text(accounts + "other:!:1100:1101::/home/other:/usr/bin/bash\n")
    before = edit_fixture(path, *replace)
    with root_image(path) as image, mounted(command, image, user="linxnu") as files:
        try:
            files.launchers()
        except LauncherError:
            pass
        else:
            raise AssertionError("Read personal launchers with a duplicate account UID")
    require(files.released and digest(path) == before, "Rejected account inspection changed the mounted root")
    print("PASS read-only personal launcher discovery, account ownership, hidden IDs and duplicate UID refusal")


def installed_launchers(command):
    from desktop_inputs import read_pond
    from pond import seed_shell

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder, "launch.img")
        shutil.copyfile(BUILD / "desktop-roots/ext4.img", path)
        desktop = "/usr/share/applications"
        edits = ["mkdir " + desktop]
        for directory in ("/usr", "/usr/share", desktop):
            edits.extend((f"set_inode_field {directory} uid 0", f"set_inode_field {directory} mode 040755"))
        expected = install_shell(folder, edits) if os.environ.get("POND_SOURCE") else None
        for stem, entry in (("org.weston.Client", "/usr/bin/weston-simple-shm %F"),
                            ("mg", "mg\nTerminal=true"), ("nnn", "nnn\nHidden=true"),
                            ("org.files.Manager", "nnn"), ("ls", "ls -l"), ("env", "env")):
            file = Path(folder, stem)
            file.write_text(f"[Desktop Entry]\nType=Application\nName={stem}\nExec={entry}\n")
            dest = f"{desktop}/{stem}.desktop"
            owner = 1100 if stem == "env" else 0
            edits.extend((f"write {stem} {dest}", f"set_inode_field {dest} uid {owner}",
                          f"set_inode_field {dest} mode 0100644"))
        before = edit_fixture(path, *edits)
        with root_image(path) as image, mounted(command, image) as files:
            components = read_pond(files)
            require(components == expected, "Installed Pond shell differs from the pinned sources")
            prepared = files.select_desktop(5, ("cat",), linux=True, profile=PROFILE, discover=True)
            require(prepared.launchers == {"weston-simple-shm": False, "mg": True} and set(prepared.names) ==
                    {"bash", "cat", "weston-simple-shm", "foot", "mg"}, "Unexpected automatic command selection")
        require(files.released and digest(path) == before, "Launcher discovery changed the mounted root")
        personal_launchers(command, path, prepared.launchers)
        if expected:
            cache = Path(folder).resolve() / "build/pond"
            seed_shell(cache, components)
            require(all((cache / name).read_bytes() == data for name, data in expected.items()),
                    "Did not reuse the verified Pond shell")
            print("PASS inspected and cached all 40 installed Pond components after clean release")
    print("PASS selected an installed Wayland app and terminal editor alongside required commands read-only")


def check_graphics_aliases(command, path):
    from pond import library_member

    library = Path("/usr/lib/libQt6QuickShapes.so.6")
    target = library_member(library)
    resource = "/usr/lib/qt6/qml/QtQuick/Shapes/qmldir"

    before = edit_fixture(path, f"link {library} {target}", f"unlink {library}", f"symlink {library} {target.name}")
    with root_image(path) as image, mounted(command, image) as files:
        require(check_desktop_programs(files) == PROFILE, "Setup rejected the signed Qt library alias")
    require(files.released and digest(path) == before, "Graphics check changed the mounted root")
    before = edit_fixture(path, f"link {target} {target}.other", f"unlink {library}",
                          f"symlink {library} {target.name}.other", f"unlink {resource}")
    with root_image(path) as image:
        try:
            installation(mounted(command, image), 1, ())
        except DesktopMismatch as error:
            require(str(library) in str(error) and resource in str(error) and ".other" not in str(error),
                    "Setup did not identify the unmatched library and missing Qt data")
        else:
            raise AssertionError("Setup accepted a different library link and missing graphics data")
    require(digest(path) == before, "Setup changed the rejected root")
    print("PASS accepted a versioned Qt library, refused a different link to the same bytes and a missing QML index")


def images(command):
    require(command, "Missing inspection command")
    installed_launchers(command)
    for kind in VOLUMES:
        path = BUILD / "desktop-roots" / (kind + ".img")
        with root_image(path) as image:
            before = digest(path)
            with mounted(command, image) as files:
                check_summary(files)
                if os.environ.get("POND_SOURCE"):
                    require(check_desktop_programs(files) == PROFILE, "Wrong graphical file profile")
            if PROFILE not in BASE_PROFILES:
                try:
                    prepare_libraries(mounted(command, image))
                except DesktopMismatch as error:
                    require("installed libraries" in str(error), "Unexpected Aurora library check failure")
                else:
                    raise AssertionError("Accepted libraries from a different desktop profile")
            require(digest(path) == before, "Image changed during inspection")
        print(f"PASS {kind} resolved desktop dependencies without executing installed programs")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "mismatch.img"
        shutil.copyfile(BUILD / "desktop-roots/ext4.img", path)
        if os.environ.get("POND_SOURCE"):
            check_graphics_aliases(command, path)
            shutil.copyfile(BUILD / "desktop-roots/ext4.img", path)
        change(path, "lib/libinput.so.10")
        with root_image(path) as image, mounted(command, image) as files:
            require(matching_profile(files) is None, "Suggested a build for a changed input library")
            try:
                check_desktop_programs(files)
            except DesktopMismatch as error:
                require("/usr/lib/libinput.so.10" in str(error), "Missing incompatible library path")
            else:
                raise AssertionError("Setup accepted changed libinput")
        print("PASS changed libinput matched no desktop profile")
        for name in ("niri", "quickshell"):
            shutil.copyfile(BUILD / "desktop-roots/ext4.img", path)
            change(path, "bin/" + name)
            before = digest(path)
            with root_image(path) as image:
                try:
                    installation(mounted(command, image), 1, ())
                except DesktopMismatch as error:
                    require(f"/usr/bin/{name}" in str(error) and PROFILE in str(error),
                            "Setup did not identify the incompatible desktop program and build")
                else:
                    raise AssertionError(f"Setup accepted a changed {name} binary")
            require(digest(path) == before, "Setup changed the rejected Linux root")
        print("PASS setup rejected changed Niri and Quickshell before preparing commands")


def probe(binary, fd, selection):
    with media_handles(fd, selection) as (fds, env):
        return subprocess.run([binary], input=b"\0\0", capture_output=True, env=env, pass_fds=fds, timeout=40)


def rejected(result, stage):
    return (result.returncode == 125 and not result.stdout and
            b"Attachment rejected at " + stage + b"\n" in result.stderr and
            RELEASED not in result.stderr and b" unmounted, " not in result.stderr)


def refused(binary, fd, selection, stage):
    require(rejected(probe(binary, fd, selection), stage), "Expected rejection at " + stage.decode())


@contextlib.contextmanager
def interrupted(command, handles):
    client, server = socket.socketpair()
    with client, server, handles as (fds, env), launch(
            command, stdin=server, stdout=server, stderr=subprocess.PIPE, pass_fds=fds, env=env) as process:
        server.close()
        client.settimeout(45)
        require("bash" in Files(client).inventory(), "Reader did not inspect the test volume")
        yield
        process.kill()
        _, log = process.communicate(timeout=10)
        require(process.returncode == -signal.SIGKILL and RELEASED not in log and b" unmounted, " not in log,
                "Expected an interrupted reader without normal shutdown")


def recover(fd, selection):
    with interrupted([FIXTURE], media_handles(fd, selection)):
        refused(FIXTURE, fd, selection, b"claim")
    deadline = time.monotonic() + 5
    for delay in (0, 0.1, 0.25, 0.5, 1, 2):
        if delay:
            time.sleep(delay)
        result = probe(FIXTURE, fd, selection)
        if not rejected(result, b"claim") or time.monotonic() >= deadline:
            break
    require(not result.returncode and not result.stdout and result.stderr.count(RELEASED) == 1 and
            result.stderr.count(b" unmounted, ") == 1, "Claim unavailable after reader interruption")


def readiness(args):
    require(len(args) >= 3, "Missing desktop check binaries")
    compositor, panel, service = [[*args[:-3], Path(program).resolve()] for program in args[-3:]]
    clients = applications(offline=True)
    for kind in VOLUMES:
        source = BUILD / "desktop-roots" / (kind + ".img")
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder) / "work"
            work.mkdir()
            for name in ("", "niri", "quickshell", "foot"):
                path = source
                if name:
                    path = Path(folder) / "fixture.img"
                    shutil.copyfile(source, path)
                    if name == "foot":
                        for member in ("lib/libfcft.so.4", "bin/mg"):
                            change(path, member, clients[Path("usr", member)])
                    else:
                        change(path, "bin/" + name)
                with tempfile.TemporaryFile() as errors, root_image(path) as image:
                    before = digest(path)
                    with shared_root(service, image, work, errors) as root:
                        if name == "foot":
                            matches = check_commands(root)
                            require(set(matches) == commands() and
                                    {key for key, ok in matches.items() if not ok} == {"foot", "mg"} and
                                    "foot, mg" in " ".join(report_lines(matches)), "Wrong command mismatch list")
                        try:
                            matches = check_desktop(root, work, errors, compositor, panel, foot=True)
                        except DesktopMismatch as error:
                            require(name and str(error).split()[0].lower() == name, "Wrong failed program")
                            if name != "foot":
                                require(f"/usr/bin/{name}" in str(error), "Missing mismatched desktop path")
                        else:
                            require(not name, "Accepted changed desktop program")
                            require(set(matches) == commands() and all(matches.values()), "Incomplete startup check")
                    log = os.pread(errors.fileno(), 1 << 20, 0)
                    require(log.count(b" unmounted, ") == 1 and b"Launching config" not in log and
                            b"Wayland GLES renderer" not in log, "Desktop check executed a program")
                    require((name in ("niri", "quickshell")) == (b"Linux graphical root verification failed" in log),
                            "Unexpected verification status")
                    require(not os.listdir(work) and digest(path) == before, "Desktop check changed files")
        print(f"PASS {kind} verified {len(commands())} commands, rejected changed Niri, Quickshell and Foot dependencies")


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
    user = "linxnu" if kind == "btrfs-split" else None
    work = Path(folder) / "work"
    work.mkdir()
    with tempfile.TemporaryFile() as errors:
        matches = {}
        with desktop_root(fd, selection, work, errors, service=BUILD / "fixture-root", report=matches,
                          user=user) as root:
            require(set(matches) == commands() and all(matches.values()), "Incomplete attached command check")
            identity = session_owner(root, user)
            if user:
                require(identity == (1100, 1101), "Wrong account on the selected volume")
            refused(FIXTURE, fd, selection, b"claim")
            verify(root, user=user)
            with contextlib.redirect_stdout(io.StringIO()) as summary, mounted_workstation(
                    root, work, fullscreen, errors, verify_drawable=True, timing=fullscreen,
                    show_apps=True, verified=matches, identity=identity) as state:
                check_window(state, errors, fullscreen, home=bool(user))
            if fullscreen:
                timing = summary.getvalue()
                require(timing.startswith("AppKit initially requested ") and len(timing.splitlines()) == 7
                        and "Metal presentation interval" in timing, "No timing report from partition launcher")
                print(timing, end="")
            else:
                require(not summary.getvalue(), "Unexpected timing report")
        log = os.pread(errors.fileno(), 1 << 20, 0)
        require(not os.listdir(work) and log.count(RELEASED) == 1 and log.count(b" unmounted, ") == 1,
                "Missing desktop shutdown or media release")
        require(log.count(b"Niri files on read-only Linux root") == 2 and
                log.count(b"Quickshell files on read-only Linux root") == 2, "Missing preflight or runtime checks")
        check_log(log, fullscreen, kind)


def encrypted_device():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder).resolve() / "test.img"
        source = path.with_name("signature.img")
        uid = uuid4()
        with source.open("xb") as volume:
            volume.write(b"LUKS\xba\xbe\x00\x02")
            volume.truncate(128 << 20)
        table(source, path, 512, selected=uid.bytes_le)
        path.chmod(0o400)
        before = digest(path)
        with attached(path) as (parent, child, fd):
            selection = (uid, parent, child, path.stat().st_size, 512, 2 << 20, source.stat().st_size, "data")
            result = probe(BUILD / "fixture-probe", fd, selection)
            require(result.returncode == 65 and not result.stdout and result.stderr.count(RELEASED) == 1 and
                    b"Partition rejected at LUKS signature\n" in result.stderr, "Unexpected encrypted probe")
            try:
                with reader([FIXTURE], media_handles(fd, selection), RELEASED, report=inspection_status) as files:
                    files.inventory()
            except DesktopMismatch as error:
                require("LUKS" in str(error), "Unexpected inspection error")
            else:
                raise AssertionError("Inspected a partition with a LUKS signature")
            result = probe(FIXTURE, fd, selection)
            require(result.returncode == 125 and not result.stdout and b"PASS " not in result.stderr and
                    b"Partition rejected at LUKS signature\n" in result.stderr, "Could not reclaim the refused partition")
        require(digest(path) == before, "LUKS signature check modified the test image")
    print("PASS refused a LUKS signature before mount, reclaimed the partition and verified unchanged bytes")


def devices(desktop=False):
    require(sys.platform == "darwin" and os.geteuid() != 0, "Expected an unprivileged Mac runner")
    if not desktop:
        encrypted_device()
    volumes = (*VOLUMES, "btrfs-split") if desktop else VOLUMES
    for kind in volumes:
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
                    result = probe(BUILD / "fixture-probe", fd, selection)
                    require(result.stdout == kind.split("-")[0].encode() + b"\n" and
                            probe_report(result.returncode, result.stdout, result.stderr) and
                            b" unmounted, " not in result.stderr, "Expected a read-only check without a mount")
                    refused(BUILD / "media-probe", fd, selection, b"internal media")
                    refused(BUILD / "fixture-probe", fd, (uuid4(), *selection[1:]), b"metadata")
                    print(f"PASS {kind} headers verified on the selected GPT child without mounting")
                    with reader([FIXTURE], media_handles(fd, selection), RELEASED, report=report) as files:
                        check_summary(files)
                        refused(FIXTURE, fd, selection, b"claim")
                    recover(fd, selection)
                with reader([FIXTURE], media_handles(fd, selection), RELEASED, report=report) as files:
                    require("bash" in files.inventory(), "Failed to reclaim the test volume")
            require(digest(path) == before, "Test device changed during inspection")
        if not desktop:
            print(f"PASS {kind} reclaimed the same read-only device after SIGKILL, backing image unchanged")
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
