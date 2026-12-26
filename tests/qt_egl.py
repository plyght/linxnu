import os
import re
import sys
import tempfile
import time
from pathlib import Path

from desktop_commands import locked, output_rows, type_line
from desktop_session import CLIENT_CONFIG, LAYER, WIDTH, captures, check_clock, check_switch, desktop, dismiss, require
from pond_calendar import check_calendar
from session import command_stream, root_image, shared_root
from volumes import digest


def check_report(log, mode):
    renderer = b"ANGLE Metal Renderer" if mode == "metal" else b"softpipe"
    qt = re.findall(rb"qt.rhi.general: OpenGL VENDOR: .*? RENDERER: (.+?) VERSION: OpenGL ES 3\.", log)
    displays = re.findall(rb"Wayland GLES renderer (.+)", log)
    require(qt and len(displays) >= 3 and all(renderer in entry for entry in qt + displays),
            "Expected Qt Quick and Niri on the selected GLES renderer")
    require(b"Exiting due to IPC request" in log and b"GLES validation " not in log and
            b"Failed to copy" not in log, "Unclean Qt EGL exit")
    for label in (b"EGL shared", b"GPU"):
        reports = re.findall(rb"Wayland " + label + rb" buffers (\d+) submitted, (\d+) released, "
                             rb"(\d+) callbacks, (\d+) peak in flight", log)
        require(len(reports) == (1 if label == b"GPU" else len(displays) - 1), "Missing EGL buffer accounting")
        for report in reports:
            sent, released, done, peak = map(int, report)
            require(sent == released == done and sent >= 3 and peak in (1, 2), "Incomplete EGL buffer retirement")
            print(f"PASS {label.decode()} released and acknowledged {sent} frames, peak {peak}")


def exercise(cwd, frames, errors, compositor, panel):
    with desktop(compositor, cwd, CLIENT_CONFIG, frames, errors) as (session, niri):
        stream = captures(frames, niri)
        next(stream)
        require(session.request("Layers") == {"Layers": []}, "Unexpected layer on startup")
        with session.connection() as ipc, session.application(panel, shell=True, channels={"niri": ipc}):
            check_clock((frame[:32 * WIDTH * 4] for frame in stream), WIDTH)
            require(session.request("Layers") == {"Layers": [LAYER]}, "Missing Qt EGL top layer")
            check_switch(session, stream)
            check_calendar(session, stream)
        require(session.request("Layers") == {"Layers": []}, "Qt EGL layer survived exit")


def commands(cwd, frames, errors, path, image, compositor, panel, bash):
    with shared_root(bash, image, cwd, errors) as root, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri)
        dismiss(session, stream, next(stream))
        with command_stream(bash, root, cwd, errors) as (client, shell), session.connection() as ipc:
            channels = {"niri": ipc, "shell": client}
            with session.application(panel, shell=True, channels=channels) as qs:
                client.close()
                ipc.close()
                deadline = time.monotonic() + 45
                while next(stream).count(bytes.fromhex("241810ff")) <= 240000:
                    require(time.monotonic() < deadline, "Bash window never appeared")
                window, = session.request("Windows")["Windows"]
                require(window["title"] == "Bash" and window["is_focused"], "Missing focused Bash window")
                require(session.request("Layers") == {"Layers": [LAYER]}, "Missing simultaneous Pond panel")
                locked(path)
                check_clock((frame[:32 * WIDTH * 4] for frame in stream), WIDTH)
                for count, line in enumerate(("echo 42", "echo $((6*7))"), 1):
                    type_line(session.seat, line)
                    deadline = time.monotonic() + 42
                    while len(lines := output_rows(next(stream))) < count:
                        require(time.monotonic() < deadline and shell.poll() is None and qs.poll() is None,
                                "Missing Bash command output")
                    require(len(lines) == count, "Unexpected number of Bash responses")
                require(lines[0] == lines[1], "Rendered Bash arithmetic did not match")
                type_line(session.seat, "exit 0")
                require(shell.wait(timeout=35) == 0, "Bash did not exit cleanly")
                session.request({"Action": {"CloseWindow": {"id": window["id"]}}})
                deadline = time.monotonic() + 45
                while session.request("Windows")["Windows"]:
                    require(time.monotonic() < deadline, "Bash window did not close")
                    next(stream)
                check_clock((frame[:32 * WIDTH * 4] for frame in stream), WIDTH)
                require(session.request("Layers") == {"Layers": [LAYER]}, "Closing Bash also closed the panel")
                locked(path)
        require(session.request("Windows") == {"Windows": []} and session.request("Layers") == {"Layers": []},
                "Window or layer survived EGL Quickshell exit")


def run(mode, *args):
    root = args[:1] == ("--root",)
    count = 3 if root else 2
    require(mode in ("linux", "metal") and len(args) >= count + 2 * root,
            "Expected renderer, [--root image], Niri, EGL Quickshell and optional Bash")
    prefix = args[2 * root:-count]
    programs = [[*prefix, Path(binary).resolve()] for binary in args[-count:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            if root:
                path = Path(args[1])
                with root_image(path) as image:
                    before = digest(path)
                    commands(cwd, frames, errors, path, image, *programs)
                    require(digest(path) == before, "Linux root changed")
            else:
                exercise(cwd, frames, errors, *programs)
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:16384])
        require(not os.listdir(cwd), "An app wrote to its host working directory")
        if root:
            require(b"Verified 97 Niri files" in log and b"Verified 166 Quickshell files" in log and
                    len(re.findall(rb"PASS (ext4|btrfs) unmounted, [1-9]\d* reads,", log)) == 1,
                    "Missing shared-root verification or clean unmount")
            print("PASS Pond panel and Bash shared one read-only root and rendered matching arithmetic")
        check_report(log, mode)
        print("PASS hosted Pond panel rendered using OpenGL ES 3")


if __name__ == "__main__":
    run(*sys.argv[1:])
