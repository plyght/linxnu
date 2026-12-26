import argparse
import contextlib
import select
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from private_bus import session_bus
from pty_bridge import terminal_stream
from session import command_stream, desktop, root_image, shared_root

BUILD = Path(__file__).resolve().parents[1] / "build"


def dismiss_overlay(seat):
    for state in (1, 0):
        ns = time.monotonic_ns()
        seat.sendall(struct.pack("<qqHHi", ns // 10**9, ns // 1000 % 10**6, 1, 1, state))


def running(notice, compositor, panel, shell):
    if select.select([notice], [], [], 0.25)[0]:
        if notice.recv(1) != b"C":
            raise RuntimeError("Window controller disconnected")
        return False
    if compositor.poll() is not None:
        raise RuntimeError("The Linux compositor stopped")
    return panel.poll() is None and shell.poll() is None


@contextlib.contextmanager
def workstation(filesystem, fullscreen, errors, *, verify_drawable=False, terminal=False, egl=False):
    if filesystem not in ("ext4", "btrfs-16"):
        raise ValueError("Unknown test filesystem")
    path = BUILD / "desktop-roots" / (filesystem + ".img")
    with root_image(path) as image, tempfile.TemporaryDirectory() as cwd, shared_root(
            [BUILD / "desktop-root"], image, cwd, errors) as root, mounted_workstation(
                root, cwd, fullscreen, errors, verify_drawable=verify_drawable, terminal=terminal, egl=egl) as state:
        yield state


@contextlib.contextmanager
def mounted_workstation(root, cwd, fullscreen, errors, *, verify_drawable=False, terminal=False, egl=False):
    command = [BUILD / "root-winit", "--fullscreen" if fullscreen else "--window"]
    if verify_drawable:
        command.append("--verify-drawable")
    parent, window = socket.socketpair()
    with parent, window, session_bus(
            [BUILD / "dbus-daemon"], cwd, errors) as bus, desktop(
                command, cwd, None, subprocess.DEVNULL, errors, notify=window, root=root) as (session, niri):
        window.close()
        dismiss_overlay(session.seat)
        connection = terminal_stream if terminal else command_stream
        with connection([BUILD / "desktop-root"], root, cwd, errors, bus=bus, compositor=session) as (client, shell):
            with session.connection() as events:
                channels = {"terminal" if terminal else "shell": client, "niri": events}
                client_name = "root-qs-egl" if egl else "root-qs"
                with session.application([BUILD / client_name], shell=True, channels=channels, bus=bus) as panel:
                    client.close()
                    events.close()
                    yield session, parent, niri, panel, shell


def main():
    parser = argparse.ArgumentParser(description="Open the read-only Arch Linux ARM test session on macOS")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--window", action="store_false", dest="fullscreen")
    mode.add_argument("--fullscreen", action="store_true")
    parser.set_defaults(fullscreen=True)
    parser.add_argument("--filesystem", choices=("ext4", "btrfs-16"), default="ext4")
    parser.add_argument("--terminal", action="store_true", help="Use interactive Bash on a private PTY")
    parser.add_argument("--qt-egl", action="store_true", help="Render Quickshell with the experimental GLES build")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("The AppKit session requires macOS")
    with workstation(args.filesystem, args.fullscreen, None, terminal=args.terminal, egl=args.qt_egl) as state:
        _, notice, niri, panel, shell = state
        try:
            while running(notice, niri, panel, shell):
                pass
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
