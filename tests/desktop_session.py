import os
import re
import struct
import sys
import tempfile
import time
from pathlib import Path

from winit import CLIENT_CONFIG, SIZE, WIDTH, HEIGHT, message, require
from quickshell import LAYER, check_clock
from nested import send_input
from volumes import digest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from session import desktop


def captures(frames, process):
    count = 0
    while True:
        deadline = time.monotonic() + 25
        while os.fstat(frames.fileno()).st_size < (count + 1) * SIZE:
            require(time.monotonic() < deadline and process.poll() is None, "No new desktop frame")
            time.sleep(0.01)
        data = os.pread(frames.fileno(), SIZE, count * SIZE)
        require(len(data) == SIZE and data[:16] == b"".join(
            n.to_bytes(4, "little") for n in (WIDTH, HEIGHT, 0, 1)), "Wrong frame dimensions")
        count += 1
        yield data[16:]


def dismiss(session, stream, overlay):
    require(len(set(memoryview(overlay).cast("I"))) > 150, "Missing hotkey overlay")
    for value in (1, 0):
        ns = time.monotonic_ns()
        session.seat.sendall(struct.pack("<qqHHi", ns // 10**9, ns // 1000 % 10**6, 1, 1, value))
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


def exercise(cwd, frames, errors, compositor, panel, weston, image, pond):
    config = CLIENT_CONFIG if image is None else None
    with desktop(compositor, cwd, config, frames, errors, image) as (session, niri):
        stream = captures(frames, niri)
        original = next(stream)
        if image is not None:
            original = dismiss(session, stream, original)
        require(session.request("Layers") == {"Layers": []}, "Unexpected layer on startup")
        session.ipc.settimeout(20)
        session.ipc.sendall(b'"EventStream"\n')
        with session.ipc.makefile("rb") as events, session.application(panel, shell=True) as qs:
            require(message(events) == {"Ok": "Handled"}, "Missing Niri events")
            check_clock((frame[:32 * WIDTH * 4] for frame in stream), WIDTH)
            require(session.request("Layers") == {"Layers": [LAYER]}, "Quickshell missing from top layer")
            print("PASS hosted Quickshell panel, monitor geometry and ticking clock", flush=True)
            if pond:
                check_switch(session, stream)
            with session.application(weston):
                for _ in range(64):
                    event = message(events)
                    if "WindowOpenedOrChanged" in event:
                        item = event["WindowOpenedOrChanged"]["window"]
                        if item["is_focused"] and item["title"] == "simple-shm":
                            break
                else:
                    raise ValueError("No focused Weston client")
                for _ in range(12):
                    frame = next(stream)
                    pixels = memoryview(frame)[32 * WIDTH * 4:].cast("I")
                    if frame[:4] == bytes.fromhex("372315ff") and len(set(pixels)) > 256:
                        break
                else:
                    raise ValueError("No app pixels below the panel")
                require(qs.poll() is None and session.request("Layers") == {"Layers": [LAYER]},
                        "Quickshell exited while Weston was active")
                session.request({"Action": {"CloseWindow": {"id": item["id"]}}})
            require(session.request("Windows") == {"Windows": []}, "Weston window survived exit")
            print("PASS separate Quickshell and Weston processes displayed together", flush=True)
        require(session.request("Layers") == {"Layers": []}, "Quickshell layer survived exit")
        deadline = time.monotonic() + 15
        while next(stream) != original:
            require(time.monotonic() < deadline, "Desktop did not return to its first frame")


def run(mode, *args, image=None):
    require(mode in ("metal", "linux") and len(args) >= 3, "Expected renderer, Niri, Quickshell and Weston")
    pond = args[:1] == ("--pond",)
    prefix = list(args[int(pond):-3])
    commands = [[*prefix, Path(path).resolve()] for path in args[-3:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            exercise(cwd, frames, errors, *commands, image, pond)
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:16384])
        require(not os.listdir(cwd), "An app wrote to its host working directory")
        if image is not None:
            require(b"Verified 97 Niri files on read-only Linux root" in log and
                    re.search(rb"PASS (ext4|btrfs) unmounted, [1-9]\d* reads,", log),
                    "Niri did not verify and unmount the Linux root")
        require(b"Configuration Loaded" in log and b"Exiting due to IPC request" in log and
                b"Failed to copy" not in log and b"simple-shm exiting" in log, "Missing clean client exit")
        require((b"ANGLE Metal Renderer" if mode == "metal" else b"softpipe") in log, "Unexpected renderer")
        require(len(re.findall(rb"Wayland client shared [1-9]\d* pools", log)) == 2, "Missing shared buffers")
        total, releases, callbacks, peak = map(int, re.search(
            rb"Wayland GPU buffers (\d+) submitted, (\d+) released, (\d+) callbacks, (\d+) peak in flight", log).groups())
        require(total == releases == callbacks and peak in (1, 2) and total >= 5, "Incomplete buffer retirement")
        print(f"PASS both apps closed, original desktop restored, {total} frames released and acknowledged")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--image"]:
        require(len(sys.argv) >= 7, "Expected an image, renderer, Niri, Quickshell and Weston")
        path = Path(sys.argv[2])
        require(path.is_file() and not path.is_symlink(), "Expected a regular Linux image")
        before = digest(path)
        with path.open("rb") as image:
            run(*sys.argv[3:], image=image)
        require(before == digest(path), "Desktop modified the Linux image")
        print("PASS read-only Linux desktop session, image unchanged")
    else:
        run(*sys.argv[1:])
