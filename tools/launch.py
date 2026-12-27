import argparse
import contextlib
import functools
import os
import select
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from applications import FOOT, available, discovered_menu, menu
from file_drop import drops
from file_export import exports, file_channel
from home_files import home_files
from pond_settings import niri_config, preferences
from pcm_output import Playback
from private_bus import session_bus
from pty_bridge import terminal_stream
from session import client_env, command_stream, desktop, root_image, session_owner, shared_root
from wayland_text import text_selection

BUILD = Path(__file__).resolve().parents[1] / "build"


class MetalUnavailable(RuntimeError):
    pass


def desktop_runner(egl, selected, partition):
    if selected:
        return "media-selected-desktop" if partition else "selected-desktop"
    return "desktop-egl" if egl else "desktop-root"


@contextlib.contextmanager
def metal_buffers(enabled, *, selected=False, partition=False, runner=None):
    if not enabled:
        yield
        return
    if sys.platform != "darwin" or os.environ.get("LINXNU_METAL_SHM") == "cpu":
        raise MetalUnavailable("Metal buffers require macOS with GPU transfers available.")
    if runner is None:
        runner = desktop_runner(True, selected, partition)
    programs = [BUILD / name for name in ("root-winit", "root-qs-egl", runner)]
    files = [*programs, *(BUILD / "angle" / name for name in ("libEGL.dylib", "libGLESv2.dylib"))]
    if any(path.is_symlink() or not path.is_file() or not os.access(path, os.X_OK) for path in files):
        if selected and partition:
            raise MetalUnavailable("Build mac-partition and mac-media-selected before using Metal.")
        target = "mac-selected-desktop" if selected else "mac-egl-commands"
        raise MetalUnavailable(f"Build mac-workstation, mac-quickshell-egl-root and {target} first.")
    mode = "LINXNU_METAL_UPLOAD"
    env = client_env()
    env[mode] = "required"
    try:
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", *files], env=env, check=True,
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        if selected:
            commands = subprocess.check_output([programs[-1], "--list-command-graphics"], stdin=subprocess.DEVNULL,
                                               env=env, timeout=20)
            modes = [line.partition(b"\t")[2] for line in commands.splitlines()]
            if not modes or not set(modes) <= {b"default", b"EGL", b"Vulkan", b"GTK GLES"}:
                raise MetalUnavailable("The command set did not report its graphics requirements. Run setup again.")
            if b"Vulkan" in modes:
                subprocess.run([sys.executable, "-B", "gpu/moltenvk.py", "--offline"], check=True, env=env,
                               cwd=BUILD.parent, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        for program in programs:
            result = subprocess.run([program, "--check-metal-buffers"], env=env, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=30)
            wayland = selected and program == programs[-1] and result.stdout == b"Wayland commands only\n"
            if result.returncode or (result.stdout != b"Metal buffers ready\n" and not wayland):
                raise MetalUnavailable(f"{program.name} could not initialize Metal transfers and shared events.")
    except (OSError, subprocess.SubprocessError) as error:
        raise MetalUnavailable("Metal dependency verification failed.") from error
    previous = os.environ.get(mode)
    os.environ[mode] = env[mode]
    try:
        yield
    finally:
        if previous is None:
            del os.environ[mode]
        else:
            os.environ[mode] = previous


def dismiss_overlay(seat):
    for state in (1, 0):
        ns = time.monotonic_ns()
        seat.sendall(struct.pack("<qqHHi", ns // 10**9, ns // 1000 % 10**6, 1, 1, state))


def output_scale(session, event):
    if event not in (b"1", b"2"):
        raise RuntimeError("Invalid AppKit backing scale")
    scale = int(event)
    output = session.request("Outputs")["Outputs"]["winit"]
    if output["logical"]["scale"] != scale:
        action = {"Scale": {"scale": {"Specific": scale}}}
        reply = session.request({"Output": {"output": "winit", "action": action}})
        if reply.get("OutputConfigChanged") != "Applied":
            raise RuntimeError("Niri refused the AppKit backing scale")
        output = session.request("Outputs")["Outputs"]["winit"]
        if output["logical"]["scale"] != scale:
            raise RuntimeError("Niri did not apply the AppKit backing scale")
    return output


def pasteboard(option, data=b""):
    result = subprocess.run([BUILD / "pasteboard", option], input=data, capture_output=True,
                            env=client_env(), timeout=4, check=True)
    return result.stdout


def transfer_text(selection, event, board=pasteboard):
    if selection is None:
        raise ValueError("Clipboard disabled")
    if event == b"P":
        selection.offer(board("--read"))
    elif event == b"Y":
        board("--write", selection.read())
    else:
        raise ValueError("Unknown clipboard request")


def running(session, notice, compositor, panel, shell):
    if select.select([notice], [], [], 0.25)[0]:
        event = notice.recv(1)
        if not event:
            raise RuntimeError("Window controller disconnected")
        if event == b"C":
            return False
        if event in (b"P", b"Y"):
            try:
                transfer_text(session.clipboard, event)
            except (ValueError, OSError, subprocess.SubprocessError):
                print("Clipboard transfer failed. Use plain UTF-8 text up to 64 KiB.", file=sys.stderr)
        else:
            output_scale(session, event)
    if compositor.poll() is not None:
        raise RuntimeError("The Linux compositor stopped")
    return panel.poll() is None and shell.poll() is None


@contextlib.contextmanager
def workstation(filesystem, fullscreen, errors, *, verify_drawable=False, terminal=False, egl=False, foot=False,
                app_egl=False, selected=False, user=None, sidebar=False, clipboard=False):
    if filesystem not in ("ext4", "btrfs-16", "btrfs-split"):
        raise ValueError("Unknown test filesystem")
    path = BUILD / "desktop-roots" / (filesystem + ".img")
    service = BUILD / ("selected-desktop" if selected else "desktop-root")
    if selected and (not service.is_file() or not os.access(service, os.X_OK)):
        raise FileNotFoundError("Build mac-selected-desktop first.")
    with root_image(path) as image, tempfile.TemporaryDirectory() as cwd, shared_root(
            [service], image, cwd, errors, user=user) as root, mounted_workstation(
                root, cwd, fullscreen, errors, verify_drawable=verify_drawable, terminal=terminal, egl=egl, sidebar=sidebar,
                foot=foot, runner=desktop_runner(app_egl, selected, False), show_apps=True,
                identity=session_owner(root, user), clipboard=clipboard) as state:
        yield state


@contextlib.contextmanager
def desktop_clients(session, root, bus, cwd, errors, bash, panel, *, terminal=False, foot=False, applications=(),
                    writable=False, extra=(), keywords=None, x11=()):
    if terminal and foot:
        raise ValueError("Choose one terminal")
    connection = functools.partial(terminal_stream, panel=True) if terminal else command_stream
    with preferences(root, sidebar="--pond-sidebar" in panel, writable=writable) as settings, \
            home_files(root, sidebar="--pond-sidebar" in panel, writable=writable) as files, \
            menu(applications, bash, root, cwd, errors, bus, session,
                 writable=writable, extra=extra, keywords=keywords, x11=x11) as apps, \
            connection(bash, root, cwd, errors, bus=bus, compositor=session) as (client, shell), \
            session.connection() as events:
        channels = {"niri": events}
        if apps is not None:
            channels["apps"] = apps
        if settings is not None:
            channels["preferences"] = settings
        if files is not None:
            channels["files"] = files
        if not foot:
            channels["terminal" if terminal else "shell"] = client
        with session.application(panel, shell=True, channels=channels, bus=bus) as qs:
            events.close()
            if apps is not None:
                apps.close()
            if settings is not None:
                settings.close()
            if files is not None:
                files.close()
            if foot:
                client.sendall(FOOT + b"\nexit $?\n")
                client.shutdown(socket.SHUT_WR)
            else:
                client.close()
            try:
                yield qs, shell
            except Exception:
                if foot and errors is not None:
                    with contextlib.suppress(OSError):
                        detail = client.recv(2048, socket.MSG_DONTWAIT)
                        if detail:
                            print(f"Foot command output {detail!r}", file=sys.stderr)
                raise
            finally:
                if foot and shell.poll() is None:
                    for window in session.request("Windows")["Windows"]:
                        if window["app_id"] == "foot":
                            session.request({"Action": {"CloseWindow": {"id": window["id"]}}})


@contextlib.contextmanager
def timing_output(active):
    if not active:
        yield subprocess.DEVNULL
        return
    with tempfile.TemporaryFile() as report:
        yield report
        data = os.pread(report.fileno(), 1025, 0)
        if (len(data) <= 1024 and data.startswith(b"AppKit initially requested ") and data.endswith(b"\n")
                and data.count(b"\n") == 7 and all(c == 10 or 32 <= c < 127 for c in data)):
            print(data.decode("ascii"), end="")
        else:
            print("Frame timing unavailable.")


@contextlib.contextmanager
def mounted_workstation(root, cwd, fullscreen, errors, *, verify_drawable=False, terminal=False, egl=False,
                        foot=False, runner="desktop-root", show_apps=False, identity=None, sidebar=False,
                        verified=None, writable=False, clipboard=False, extra=(), network=False, discover=False,
                        timing=False, x11=(), audio=False, drag_out=False, drag_in=False):
    if drag_in and (not writable or identity is None):
        raise ValueError("Finder drops require a writable Linux home.")
    keywords = None
    if discover and show_apps:
        names, extra, keywords, x11 = discovered_menu(root.shell, [BUILD / runner], verified, extra=extra, x11=x11)
    else:
        names = available([BUILD / runner], verified, extra=extra) if show_apps else ()
    if show_apps and foot and "foot" not in names:
        raise ValueError("The selected desktop needs to include foot for --foot.")
    command = [BUILD / "root-winit", "--fullscreen" if fullscreen else "--window"]
    if verify_drawable:
        command.append("--verify-sidebar" if sidebar else "--verify-drawable")
    if clipboard:
        helper = BUILD / "pasteboard"
        if helper.is_symlink() or not helper.is_file() or not os.access(helper, os.X_OK):
            raise FileNotFoundError("Build the clipboard helper with make build/pasteboard first.")
        command.append("--clipboard")
    if timing:
        command.append("--timing")
    if audio:
        helper = BUILD / "playback"
        if helper.is_symlink() or not helper.is_file() or not os.access(helper, os.X_OK):
            raise FileNotFoundError("Build the audio helper with make build/playback first.")
    layout = niri_config(root, identity[0]) if sidebar and identity is not None else None
    sound = contextlib.closing(Playback([BUILD / "playback"])) if audio else contextlib.nullcontext()
    parent, window = socket.socketpair()
    with parent, window, timing_output(timing) as output, sound as playback, file_channel(drag_out) as (
            listener, sender), file_channel(drag_in) as (inbox, drop), session_bus(
            [BUILD / "dbus-daemon"], cwd, errors, identity=identity, network=network, playback=playback) as bus, desktop(
                command, cwd, None, output, errors, notify=window, root=root, export=sender, drop=drop,
                layout=layout) as (session, niri):
        window.close()
        for endpoint in (sender, drop):
            if endpoint is not None:
                endpoint.close()
        parent.settimeout(10)
        output_scale(session, parent.recv(1))
        parent.settimeout(None)
        dismiss_overlay(session.seat)
        panel_command = [BUILD / ("root-qs-egl" if egl or sidebar else "root-qs")]
        if sidebar:
            panel_command.append("--pond-sidebar")
        with drops(root.shell, identity, inbox, writable=writable), exports(session, root.shell, identity, listener), \
                (text_selection(session) if clipboard else contextlib.nullcontext()) as session.clipboard, desktop_clients(
                session, root, bus, cwd, errors, [BUILD / runner], panel_command, terminal=terminal, foot=foot,
                applications=names, writable=writable, extra=extra, keywords=keywords, x11=x11) as (panel, shell):
            yield session, parent, niri, panel, shell


def run_window(state):
    try:
        while running(*state):
            pass
    except KeyboardInterrupt:
        pass


def main():
    parser = argparse.ArgumentParser(description="Open the read-only Arch Linux ARM test session on macOS")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--window", action="store_false", dest="fullscreen")
    mode.add_argument("--fullscreen", action="store_true")
    parser.set_defaults(fullscreen=True)
    parser.add_argument("--filesystem", choices=("ext4", "btrfs-16", "btrfs-split"), default="ext4")
    parser.add_argument("--user", help="Select a regular Linux account from the image, for example linxnu")
    parser.add_argument("--clipboard", action="store_true", help="Transfer plain text with Command+Shift+V or C")
    shell = parser.add_mutually_exclusive_group()
    shell.add_argument("--terminal", action="store_true", help="Use interactive Bash on a private PTY")
    shell.add_argument("--foot", action="store_true", help="Run the installed Foot terminal with interactive Bash")
    parser.add_argument("--qt-egl", action="store_true", help="Render Quickshell with the experimental GLES build")
    parser.add_argument("--pond-sidebar", action="store_true", help="Use the Pond sidebar and daylight wallpaper with GLES")
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument("--app-egl", action="store_true", help="Use the OpenGL ES build for installed commands")
    commands.add_argument("--selected", action="store_true", help="Use the commands built by mac-selected-desktop")
    parser.add_argument("--metal-buffers", action="store_true",
                        help="Require Metal transfers for both Quickshell and installed GLES apps")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("The AppKit session requires macOS")
    try:
        with metal_buffers(args.metal_buffers, selected=args.selected), workstation(
                args.filesystem, args.fullscreen, None, terminal=args.terminal, egl=args.qt_egl or args.metal_buffers,
                foot=args.foot, app_egl=args.app_egl or args.metal_buffers, selected=args.selected,
                user=args.user, sidebar=args.pond_sidebar, clipboard=args.clipboard) as state:
            run_window(state)
    except (FileNotFoundError, MetalUnavailable, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
