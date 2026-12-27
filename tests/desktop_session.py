import contextlib
import os
import re
import socket
import sys
import tempfile
import time
from pathlib import Path

from winit import CLIENT_CONFIG, SIZE, WIDTH, HEIGHT, message, require
from quickshell import LAYER, check_clock
from nested import send_input
from pond_calendar import check_calendar
from volumes import digest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from session import desktop, root_image
from launch import dismiss_overlay


def captures(frames, process, *, fresh=False, latest=False, check=None):
    count = (os.fstat(frames.fileno()).st_size + SIZE - 1) // SIZE if fresh else 0
    while True:
        deadline = time.monotonic() + 25
        while os.fstat(frames.fileno()).st_size < (count + 1) * SIZE:
            if check is not None:
                check()
            require(time.monotonic() < deadline and process.poll() is None, "No new desktop frame")
            time.sleep(0.01)
        if latest:
            count = os.fstat(frames.fileno()).st_size // SIZE - 1
        data = os.pread(frames.fileno(), SIZE, count * SIZE)
        require(len(data) == SIZE and data[:16] == b"".join(
            n.to_bytes(4, "little") for n in (WIDTH, HEIGHT, 0, 1)), "Wrong frame dimensions")
        count += 1
        yield data[16:]


def dismiss(session, stream, overlay):
    require(len(set(memoryview(overlay).cast("I"))) > 150, "Missing hotkey overlay")
    dismiss_overlay(session.seat)
    deadline = time.monotonic() + 15
    for frame in stream:
        if frame.count(frame[:4]) > WIDTH * HEIGHT - 1024:
            return frame
        require(time.monotonic() < deadline, "Could not dismiss Niri hotkey overlay")


def check_switch(session, stream):
    left = WIDTH - 180
    times = []
    for i, color in enumerate(("899bfbff", "4fffb0ff", "899bfbff")):
        if i:
            send_input(session.seat, ((3, left + 27, 16), (1, 272, 1), (1, 272, 0),
                                      (3, WIDTH // 2, HEIGHT // 2)))
        for _ in range(24):
            panel = next(stream)[:32 * WIDTH * 4]
            rows = [panel[j:j + WIDTH * 4] for j in range(0, len(panel), WIDTH * 4)]
            start = (left + (27 if i == 1 else 0)) * 4
            pixels = sum(row[start:start + 108].count(bytes.fromhex(color)) for row in rows)
            if pixels >= 180:
                clock = [row[-480:].find(bytes.fromhex("b6dc50ff")) for row in rows]
                require(max(clock) >= 0, "Missing clock after changing time format")
                times.append(min(x for x in clock if x >= 0) // 4)
                break
        else:
            raise ValueError("Pond switch did not reach the requested state")
    require(min(times[0], times[2]) > times[1] + 8, "Pond switch failed to change the clock format")
    print("PASS upstream Pond switch changed the clock to 12 hours and back", flush=True)


def triangle(frame):
    data = memoryview(frame).cast("I")
    corners = [[], [], []]
    colors = set()
    for y in range(32, HEIGHT, 5):
        for x in range(0, WIDTH, 5):
            pixel = data[y*WIDTH+x]
            b, g, r = pixel & 255, (pixel >> 8) & 255, (pixel >> 16) & 255
            if not 252 <= b+g+r <= 258:
                continue
            colors.add(pixel)
            if max(b, g, r) > 192:
                corners[0 if b > 192 else 1 if g > 192 else 2].append((x, y))
    if len(colors) < 250 or min(map(len, corners)) < 8:
        return None
    (bx, by), (gx, gy), (rx, ry) = [
        (sum(x for x, _ in points) / len(points), sum(y for _, y in points) / len(points))
        for points in corners]
    if min(gy, ry) - by < 120 or abs(ry-gy) > 15 or abs(2*bx-rx-gx) > 20 or abs(gx-rx) < 30:
        return None
    return round(gx-rx)


def check_egl(session, frames, niri, window):
    initial = window["layout"]["window_size"]
    require(window["app_id"] == "org.freedesktop.weston.simple-egl" and initial[1] < HEIGHT,
            "Unexpected Weston EGL client or initial geometry")
    for index, size in enumerate((initial, [WIDTH, HEIGHT], initial)):
        if index:
            send_input(session.seat, ((1, 87, 1), (1, 87, 0)))
        stream = captures(frames, niri, fresh=True, latest=True)
        background = bytes.fromhex("000000ff" if index == 1 else "372315ff")
        widths = set()
        matches = 0
        deadline = time.monotonic() + 35
        for _ in range(96):
            frame = next(stream)
            if time.monotonic() >= deadline:
                break
            if frame[:4] != background:
                continue
            matches += 1
            value = triangle(frame)
            if value is not None:
                widths.add(value)
            if len(widths) >= (1 if index else 2):
                break
        active, = session.request("Windows")["Windows"]
        require(len(widths) >= (1 if index else 2),
                f"Missing shaded Weston triangle at {size}, layout {active['layout']['window_size']}, "
                f"{matches} backgrounds matched, widths {sorted(widths)}")
        require(active["id"] == window["id"] and active["layout"]["window_size"] == size,
                "Window size and rendered triangle disagree")
        print(f"PASS Weston EGL triangle at {size[0]}x{size[1]}", flush=True)
    return stream


def exercise(cwd, frames, errors, compositor, panel, weston, image, pond, egl):
    config = CLIENT_CONFIG if image is None else None
    with desktop(compositor, cwd, config, frames, errors, image) as (session, niri):
        stream = captures(frames, niri)
        original = next(stream)
        if image is not None:
            original = dismiss(session, stream, original)
        require(session.request("Layers") == {"Layers": []}, "Unexpected layer on startup")
        session.ipc.settimeout(20)
        session.ipc.sendall(b'"EventStream"\n')
        with session.ipc.makefile("rb") as events, contextlib.ExitStack() as clients:
            previous = socket.getdefaulttimeout()
            try:
                if image is None:
                    socket.setdefaulttimeout(45)
                qs = clients.enter_context(session.application(panel, shell=True))
            finally:
                socket.setdefaulttimeout(previous)
            require(message(events) == {"Ok": "Handled"}, "Missing Niri events")
            check_clock((frame[:32 * WIDTH * 4] for frame in stream), WIDTH)
            require(session.request("Layers") == {"Layers": [LAYER]}, "Quickshell missing from top layer")
            print("PASS hosted Quickshell panel, monitor geometry and ticking clock", flush=True)
            if pond:
                check_switch(session, stream)
                check_calendar(session, stream)
            title = "simple-egl" if egl else "simple-shm"
            with session.application(weston) as child:
                deadline = time.monotonic() + 30
                while True:
                    status = child.poll()
                    require(status is None, f"Weston exited before focus with status {status}")
                    windows = session.request("Windows")["Windows"]
                    focused = [w for w in windows if w["is_focused"] and w["title"] == title]
                    if focused:
                        item, = focused
                        break
                    require(time.monotonic() < deadline, f"No focused Weston client among {len(windows)} windows")
                    time.sleep(0.05)
                for _ in range(64):
                    event = message(events)
                    if "WindowOpenedOrChanged" in event:
                        opened = event["WindowOpenedOrChanged"]["window"]
                        if opened["id"] == item["id"] and opened["title"] == title:
                            break
                else:
                    raise ValueError("No Weston window event")
                if egl:
                    stream = check_egl(session, frames, niri, item)
                else:
                    for _ in range(12):
                        frame = next(stream)
                        pixels = memoryview(frame)[32 * WIDTH * 4:].cast("I")
                        if frame[:4] == bytes.fromhex("372315ff") and len(set(pixels)) > 256:
                            break
                    else:
                        raise ValueError("No app pixels below the panel")
                require(qs.poll() is None and session.request("Layers") == {"Layers": [LAYER]},
                        "Quickshell exited while Weston was active")
                if egl:
                    send_input(session.seat, ((1, 1, 1), (1, 1, 0)))
                    require(child.wait(timeout=60) == 0, "Escape did not close Weston EGL cleanly")
                    print("PASS Weston EGL handled F11 twice and exited on Escape", flush=True)
                else:
                    session.request({"Action": {"CloseWindow": {"id": item["id"]}}})
            require(session.request("Windows") == {"Windows": []}, "Weston window survived exit")
            print("PASS separate Quickshell and Weston processes displayed together", flush=True)
        require(session.request("Layers") == {"Layers": []}, "Quickshell layer survived exit")
        deadline = time.monotonic() + 15
        while next(stream) != original:
            require(time.monotonic() < deadline, "Desktop did not return to its first frame")


def run(mode, *args, image=None):
    require(mode in ("metal", "linux") and len(args) >= 3, "Expected renderer, Niri, Quickshell and Weston")
    egl = args[:1] == ("--egl",)
    args = args[int(egl):]
    pond = args[:1] == ("--pond",)
    prefix = list(args[int(pond):-3])
    commands = [[*prefix, Path(path).resolve()] for path in args[-3:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            exercise(cwd, frames, errors, *commands, image, pond, egl)
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:16384])
        require(not os.listdir(cwd), "An app wrote to its host working directory")
        if image is not None:
            reports = re.findall(rb"PASS (ext4|btrfs) unmounted, [1-9]\d* reads,", log)
            require(b"Unable to set lock marker" not in log and b"Could not lock instance" not in log,
                    "Quickshell could not acquire Linux file locks")
            require(b"Verified 97 Niri files on read-only Linux root" in log and
                    re.search(rb"Verified 1\d\d Quickshell files on read-only Linux root", log) and
                    len(reports) == 2 and len(set(reports)) == 1,
                    "Missing graphical file checks or clean Linux unmounts")
        if egl:
            report = re.findall(rb"Wayland EGL shared buffers (\d+) submitted, (\d+) released, (\d+) callbacks, "
                                rb"(\d+) peak in flight", log)
            require(len(report) == 1, "Missing Weston EGL buffer accounting")
            sent, released, done, peak = map(int, report[0])
            require(sent == released == done and sent >= 4 and peak in (1, 2),
                    "Incomplete Weston EGL buffer retirement")
            require(b"Wayland EGL shared buffers at 3 negotiated sizes" in log, "EGL framebuffers did not resize")
            print(f"PASS {sent} Weston EGL frames released and acknowledged")
        exit_line = b"simple-egl exiting" if egl else b"simple-shm exiting"
        require(b"Configuration Loaded" in log and b"Exiting due to IPC request" in log and
                b"Failed to copy" not in log and exit_line in log, "Missing clean client exit")
        renderer = b"ANGLE Metal Renderer" if mode == "metal" else b"softpipe"
        reports = re.findall(rb"Wayland GLES renderer (.+)", log)
        require(len(reports) == 1 + int(egl) and all(renderer in line for line in reports), "Unexpected renderer")
        require(len(re.findall(rb"Wayland client shared [1-9]\d* pools", log)) == 2, "Missing shared buffers")
        total, releases, callbacks, peak = map(int, re.search(
            rb"Wayland GPU buffers (\d+) submitted, (\d+) released, (\d+) callbacks, (\d+) peak in flight", log).groups())
        require(total == releases == callbacks and peak in (1, 2) and total >= 5, "Incomplete buffer retirement")
        print(f"PASS both apps closed, original desktop restored, {total} frames released and acknowledged")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--image"]:
        require(len(sys.argv) >= 7, "Expected an image, renderer, Niri, Quickshell and Weston")
        path = Path(sys.argv[2])
        with root_image(path) as image:
            before = digest(path)
            run(*sys.argv[3:], image=image)
        require(before == digest(path), "Desktop modified the Linux image")
        print("PASS read-only Linux desktop session, image unchanged")
    else:
        run(*sys.argv[1:])
