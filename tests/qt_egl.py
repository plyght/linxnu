import os
import re
import sys
import tempfile
from pathlib import Path

from desktop_session import CLIENT_CONFIG, LAYER, WIDTH, captures, check_clock, check_switch, desktop, require


def check_report(log, mode):
    renderer = b"ANGLE Metal Renderer" if mode == "metal" else b"softpipe"
    qt = re.findall(rb"qt.rhi.general: OpenGL VENDOR: .*? RENDERER: (.+?) VERSION: OpenGL ES 3\.", log)
    displays = re.findall(rb"Wayland GLES renderer (.+)", log)
    require(len(qt) == 1 and len(displays) == 2 and all(renderer in entry for entry in qt + displays),
            "Expected Qt Quick and Niri on the selected GLES renderer")
    require(b"Exiting due to IPC request" in log and b"GLES validation " not in log and
            b"Failed to copy" not in log, "Unclean Qt EGL exit")
    for label in (b"EGL shared", b"GPU"):
        reports = re.findall(rb"Wayland " + label + rb" buffers (\d+) submitted, (\d+) released, "
                             rb"(\d+) callbacks, (\d+) peak in flight", log)
        require(len(reports) == 1, "Missing EGL buffer accounting")
        sent, released, done, peak = map(int, reports[0])
        require(sent == released == done and sent >= 4 and peak in (1, 2), "Incomplete EGL buffer retirement")
        print(f"PASS {label.decode()} released and acknowledged {sent} frames, peak {peak}")


def run(mode, *args):
    require(mode in ("linux", "metal") and len(args) >= 2, "Expected renderer, Niri and EGL Quickshell")
    compositor, panel = [[*args[:-2], Path(binary).resolve()] for binary in args[-2:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            with desktop(compositor, cwd, CLIENT_CONFIG, frames, errors) as (session, niri):
                stream = captures(frames, niri)
                next(stream)
                require(session.request("Layers") == {"Layers": []}, "Unexpected layer on startup")
                with session.connection() as ipc, session.application(panel, shell=True, channels={"niri": ipc}):
                    check_clock((frame[:32 * WIDTH * 4] for frame in stream), WIDTH)
                    require(session.request("Layers") == {"Layers": [LAYER]}, "Missing Qt EGL top layer")
                    check_switch(session, stream)
                require(session.request("Layers") == {"Layers": []}, "Qt EGL layer survived exit")
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:16384])
        require(not os.listdir(cwd), "An app wrote to its host working directory")
        check_report(log, mode)
        print("PASS hosted Pond panel rendered using OpenGL ES 3")


if __name__ == "__main__":
    run(*sys.argv[1:])
