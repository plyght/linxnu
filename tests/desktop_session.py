import os
import re
import sys
import tempfile
import time
from pathlib import Path

from winit import CLIENT_CONFIG, SIZE, WIDTH, HEIGHT, message, require
from quickshell import LAYER, check_clock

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


def exercise(cwd, frames, errors, compositor, panel, weston):
    with desktop(compositor, cwd, CLIENT_CONFIG, frames, errors) as (session, niri):
        stream = captures(frames, niri)
        original = next(stream)
        require(session.request("Layers") == {"Layers": []}, "Unexpected layer on startup")
        session.ipc.settimeout(20)
        session.ipc.sendall(b'"EventStream"\n')
        with session.ipc.makefile("rb") as events, session.application(panel, shell=True) as qs:
            require(message(events) == {"Ok": "Handled"}, "Missing Niri events")
            check_clock((image[:32 * WIDTH * 4] for image in stream), WIDTH)
            require(session.request("Layers") == {"Layers": [LAYER]}, "Quickshell missing from top layer")
            print("PASS hosted Quickshell panel, monitor geometry and ticking clock", flush=True)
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
                    image = next(stream)
                    if image[:4] == bytes.fromhex("372315ff") and len(set(memoryview(image)[32*WIDTH*4:].cast("I"))) > 256:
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


def run(mode, *args):
    prefix = list(args[:-3])
    commands = [[*prefix, Path(path).resolve()] for path in args[-3:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            exercise(cwd, frames, errors, *commands)
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:16384])
        require(not os.listdir(cwd), "An app wrote outside Linux RAM")
        require(b"Configuration Loaded" in log and b"Exiting due to IPC request" in log and
                b"Failed to copy" not in log and b"simple-shm exiting" in log, "Missing clean client exit")
        require((b"ANGLE Metal Renderer" if mode == "metal" else b"softpipe") in log, "Unexpected renderer")
        require(len(re.findall(rb"Wayland client shared [1-9]\d* pools", log)) == 2, "Missing shared buffers")
        total, releases, callbacks, peak = map(int, re.search(
            rb"Wayland GPU buffers (\d+) submitted, (\d+) released, (\d+) callbacks, (\d+) peak in flight", log).groups())
        require(total == releases == callbacks and peak in (1, 2) and total >= 5, "Incomplete buffer retirement")
        print(f"PASS both apps closed, original desktop restored, {total} frames released and acknowledged")


if __name__ == "__main__":
    run(*sys.argv[1:])
