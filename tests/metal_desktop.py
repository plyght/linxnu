import os
import re
import sys
import tempfile
import time

from desktop_commands import locked, type_line
from egl_commands import LAYER, exercise, focused, require
from launch import BUILD, MetalUnavailable, metal_buffers, running, workstation
from launcher import check_log, check_timing, evidence_for, wait_window
from session import root_image
from volumes import digest


def records(log, pattern):
    return [tuple(map(int, fields)) for fields in re.findall(pattern, log)]


def check(log, metal, *, wallpaper=False):
    qt_windows = 3 if wallpaper else 2
    renderer = b"ANGLE Metal Renderer" if metal else b"softpipe"
    displays = re.findall(rb"Wayland GLES renderer (.+)", log)
    qt = re.findall(rb"qt.rhi.general: OpenGL VENDOR: .*? RENDERER: (.+?) VERSION: OpenGL ES 3\.", log)
    require(qt and len(displays) == qt_windows + 2 and all(renderer in name for name in displays + qt),
            "Missing Niri, Qt or installed app renderer")
    require(log.count(b" unmounted, ") == 1 and b"Exiting due to IPC request" in log and
            b"GLES validation " not in log and b"Failed to copy" not in log, "Unclean joint desktop session")
    frames = records(log, rb"Wayland EGL shared buffers (\d+) submitted, (\d+) released, "
                          rb"(\d+) callbacks, (\d+) peak in flight, (\d+) cancelled on unmap")
    windows = [(label, int(size), int(count), int(w), int(h)) for label, size, count, w, h in re.findall(
        rb"(App|Qt) EGL submitted (\d+) BGRA bytes, (\d+) frames at (\d+)x(\d+)", log)]
    if wallpaper:
        print("Desktop EGL windows, bytes, frames, width, height", windows, flush=True)
        print("EGL submitted, released, callbacks, peak, cancelled", frames, flush=True)
    require(len(frames) == qt_windows + 1 and all(
        sent == released == done + cancelled and cancelled <= 1 and done >= 1 and 1 <= peak <= min(sent, 2)
        for sent, released, done, peak, cancelled in frames),
            "Unbalanced EGL buffers")
    require(sorted(row[2] for row in windows) == sorted(row[0] for row in frames) and
            sorted(row[0] for row in windows) == [b"App"] + [b"Qt"] * qt_windows,
            "Missing Qt or app frame counts")
    background = None
    if wallpaper:
        output = evidence_for(True).search(log)
        require(output, "Missing fullscreen drawable")
        dimensions = tuple(map(int, output.groups()[:2]))
        matches = [row for row in windows if row[0] == b"Qt" and row[3:] == dimensions]
        require(len(matches) == 1, "Missing fullscreen Pond wallpaper")
        background = matches[0]
    for row in windows:
        _, size, count, w, h = row
        require(size and w and h and (count >= 2 or (row == background and size == 4 * w * h)),
                "Only a full Pond wallpaper may submit a single frame")
    total = sum(sent for sent, *_ in frames)
    size = sum(row[1] for row in windows)
    expected = {label: [row[2] for row in windows if row[0] == label] for label in (b"Qt", b"App")}
    minimum = {label: sum(min(n, 2) for n in counts) for label, counts in expected.items()}
    if not metal:
        uploads = records(log, rb"Niri shared uploads (\d+) Metal snapshots, (\d+) native uploads, "
                               rb"(\d+)/(\d+) pools verified, (\d+) bytes matched")
        require(len(uploads) == 1 and uploads[0][:2] == (0, total) and
                uploads[0][2] == uploads[0][3] >= sum(minimum.values()) and
                uploads[0][4] == size, "Linux reference rejected a shared frame")
        print(f"PASS Linux imported {total} frames and {size} bytes from {qt_windows} Quickshell windows and the app")
        return
    exported = pools = 0
    for label, counts in expected.items():
        sync = re.findall(label + rb" transfer sync (.+)", log)
        require(sync == [b"Metal shared event"] * len(counts), "Missing Metal producer events")
        rows = records(log, label + rb" Metal shared memory (\d+) GPU transfers, (\d+) CPU copies, "
                                  rb"(\d+)/(\d+) pools verified")
        require(len(rows) == 1, "Missing exporter counters")
        sent, copies, readbacks, count = rows[0]
        require(sent == sum(counts) and sent >= count >= minimum[label] and not copies and not readbacks,
                "Unexpected Metal transfer count, CPU copy or readback")
        require(records(log, rb"Metal " + label + rb" export (\d+) submitted, (\d+) deferred, (\d+) completed")
                == [(sent, sent, sent)], "Unfinished Metal exports")
        exported += sent
        pools += count
    require(exported == total and records(log, rb"Niri Metal transfers (\d+) snapshots, (\d+) pools, "
                                              rb"(\d+) BGRA bytes") == [(total, pools, size)],
            "Niri and its Metal clients disagree on frames, byte count or pools")
    require(records(log, rb"Metal import (\d+) submitted, (\d+) deferred, (\d+) completed")
            == [(total, total, total)] and b"Wayland producer sync Metal shared event" in log,
            "Missing import completions or display fence")
    print(f"PASS {total} Metal exports and imports, {size} bytes, {pools} pools, no CPU buffer copies")


def headless(path, commands, metal, *, queued=False):
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            with root_image(path) as image:
                before = digest(path)
                exercise(cwd, image, frames, errors, *commands, foot=False, queued=queued)
                locked(path)
            require(before == digest(path) and not os.listdir(cwd), "Session modified the image or host")
            check(os.pread(errors.fileno(), 1 << 20, 0), metal)
        finally:
            sys.stderr.buffer.write(os.pread(errors.fileno(), 32768, 0))


def fullscreen():
    path = BUILD / "desktop-roots" / "btrfs-16.img"
    before = digest(path)
    with tempfile.TemporaryFile() as errors:
        try:
            with workstation("btrfs-16", True, errors, verify_drawable=True, egl=True, app_egl=True) as state:
                session, _, niri, panel, shell = state
                original = wait_window(state, errors, True)
                type_line(session.seat, "weston-simple-egl && exit 23; exit 24")
                app = focused(session, panel, shell, "org.freedesktop.weston.simple-egl", 2)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    require(running(*state) and session.request("Layers") == {"Layers": [LAYER]},
                            "Lost the panel or fullscreen desktop during animation")
                session.request({"Action": {"CloseWindow": {"id": app["id"]}}})
                require(shell.wait(timeout=35) == 23 and niri.poll() is None and panel.poll() is None,
                        "Installed graphics command did not exit cleanly")
                deadline = time.monotonic() + 10
                while True:
                    windows = session.request("Windows")["Windows"]
                    if len(windows) == 1 and windows[0]["is_focused"]:
                        require(windows[0]["id"] == original["id"], "Bash window changed")
                        break
                    require(time.monotonic() < deadline, "Bash did not regain focus")
                    time.sleep(0.02)
            log = os.pread(errors.fileno(), 1 << 20, 0)
            check_log(log, True, "btrfs-16")
            check_timing(log)
            check(log, True)
            require(digest(path) == before, "Fullscreen session modified the image")
        finally:
            sys.stderr.buffer.write(os.pread(errors.fileno(), 32768, 0))


def run(args):
    metal = sys.platform == "darwin"
    if not metal:
        try:
            with metal_buffers(True):
                raise AssertionError("Metal requested outside macOS")
        except MetalUnavailable:
            pass
        os.environ.update(LINXNU_QT_TRANSFER="verify", LINXNU_APP_TRANSFER="verify",
                          LINXNU_METAL_UPLOAD="verify", LINXNU_METAL_PIPELINE="1")
    with metal_buffers(metal):
        apps = ("root-winit", "root-qs-egl", "desktop-egl" if metal else "ref-desktop-egl", "dbus-daemon")
        commands = [[*args, BUILD / app] for app in apps]
        path = BUILD / "desktop-roots" / "ext4.img"
        headless(path, commands, metal)
        if metal:
            os.environ["LINXNU_PACING"] = "1"
            fullscreen()
        else:
            headless(path, commands, metal, queued=True)


if __name__ == "__main__":
    run(sys.argv[1:])
