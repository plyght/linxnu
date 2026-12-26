import os
import re
import sys
import tempfile
import time

from desktop_commands import type_line
from launch import BUILD, running, workstation
from volumes import digest
from winit import require


def evidence_for(fullscreen):
    mode = b"fullscreen" if fullscreen else b"window"
    return re.compile(rb"Metal drawable verified " + mode + rb" (\d+)x(\d+) samples "
                      rb"panel=(\d+) title=(\d+) body=(\d+) input=(\d+)\n")


def wait_window(state, errors, fullscreen):
    evidence = evidence_for(fullscreen)
    session = state[0]
    limit = time.monotonic() + 55
    while running(*state):
        windows = session.request("Windows")["Windows"]
        if len(windows) == 1 and windows[0]["is_focused"] and windows[0]["title"] == "Bash":
            log = os.pread(errors.fileno(), 1 << 20, 0)
            if evidence.search(log):
                return windows[0]
        require(time.monotonic() < limit, "Missing focused Bash window or Metal drawable pixels")
    raise RuntimeError("Session closed during startup")


def check_window(state, errors, fullscreen):
    wait_window(state, errors, fullscreen)
    session, _, niri, panel, shell = state
    type_line(session.seat, "test -f /etc/xdg/niri/config.kdl && exit $((7*3)); exit 22")
    require(shell.wait(timeout=20) == 21 and not running(*state),
            "Linux Bash did not receive the expression")
    require(niri.poll() is None and panel.poll() is None, "A desktop process stopped early")


def check_log(log, fullscreen, filesystem):
    evidence = evidence_for(fullscreen)
    require(b"Exiting due to IPC request" in log and b"ANGLE Metal Renderer" in log, "Missing client or graphics")
    require((b"AppKit entered fullscreen" in log) == fullscreen, "Wrong AppKit mode")
    matches = evidence.findall(log)
    require(len(matches) == 1, "Expected one verified Metal drawable")
    width, height, panel, title, body, entry = map(int, matches[0])
    require(0 < width <= 8192 and 0 < height <= 8192 and panel >= width // 4 and
            min(title, entry) >= 64 and body >= min(4096, width * height // 512),
            "Insufficient Linux pixels in the Metal drawable")
    if fullscreen:
        require(log.index(b"AppKit entered fullscreen") < log.index(b"Metal drawable verified"),
                "Drawable was sampled before fullscreen entry")
    frames = re.search(rb"Niri display server=0 frames=(\d+)", log)
    gpu = re.search(rb"Metal submitted (\d+), shown (\d+), dropped (\d+), unreported (\d+)", log)
    require(frames and gpu and int(frames[1]) >= 2 and frames[1] == gpu[1] and
            int(gpu[1]) == sum(map(int, gpu.groups()[1:])), "Incomplete Metal frame accounting")
    print(f"PASS AppKit {'fullscreen' if fullscreen else 'window'} with Linux Bash, verified {width}x{height} drawable and {filesystem}")


def check_timing(log):
    from window import pacing_report
    counts = re.findall(rb"^Metal submitted (\d+), shown (\d+), dropped \d+, unreported \d+, "
                        rb"idle ticks (\d+), no drawable (\d+)$", log, re.MULTILINE)
    require(len(counts) == 1, "Missing fullscreen timing counts")
    pacing_report(log, *map(int, counts[0]))


def check(fullscreen):
    filesystem = "btrfs-16" if fullscreen else "ext4"
    root = BUILD / "desktop-roots" / (filesystem + ".img")
    before = digest(root)
    with tempfile.TemporaryFile() as errors:
        try:
            with workstation(filesystem, fullscreen, errors, verify_drawable=True) as state:
                check_window(state, errors, fullscreen)
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:16384])
    require(digest(root) == before and log.count(b" unmounted, ") == 1, "Unclean Linux filesystem shutdown")
    check_log(log, fullscreen, filesystem)
    if fullscreen:
        check_timing(log)
    else:
        require(b"Pacing display links" not in log, "Idle pacing measurement active by default")


if __name__ == "__main__":
    os.environ.pop("LINXNU_PACING", None)
    check(False)
    os.environ["LINXNU_PACING"] = "1"
    check(True)
