import os
import re
import sys
import tempfile
import time

from desktop_commands import type_line
from launch import BUILD, running, workstation
from volumes import digest
from winit import require


def check(fullscreen):
    filesystem = "btrfs-16" if fullscreen else "ext4"
    root = BUILD / "desktop-roots" / (filesystem + ".img")
    before = digest(root)
    with tempfile.TemporaryFile() as errors:
        try:
            with workstation(filesystem, fullscreen, errors) as (session, notice, niri, panel, shell):
                limit = time.monotonic() + 55
                while running(notice, niri, panel, shell):
                    windows = session.request("Windows")["Windows"]
                    if len(windows) == 1 and windows[0]["is_focused"] and windows[0]["title"] == "Bash":
                        if not fullscreen or b"AppKit entered fullscreen" in os.pread(errors.fileno(), 65536, 0):
                            break
                    require(time.monotonic() < limit, "Window or Bash failed to start")
                else:
                    raise RuntimeError("Session closed during startup")
                type_line(session.seat, "exit $((7*3))")
                require(shell.wait(timeout=20) == 21 and not running(notice, niri, panel, shell),
                        "Linux Bash did not receive the expression")
                require(niri.poll() is None and panel.poll() is None, "A desktop process stopped early")
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:16384])
    require(digest(root) == before and log.count(b" unmounted, ") == 2, "Unclean Linux filesystem shutdown")
    require(b"Exiting due to IPC request" in log and b"ANGLE Metal Renderer" in log, "Missing client or graphics")
    require((b"AppKit entered fullscreen" in log) == fullscreen, "Wrong AppKit mode")
    frames = re.search(rb"Niri display server=0 frames=(\d+)", log)
    gpu = re.search(rb"Metal submitted (\d+), shown (\d+), dropped (\d+), unreported (\d+)", log)
    require(frames and gpu and int(frames[1]) >= 2 and frames[1] == gpu[1] and
            int(gpu[1]) == sum(map(int, gpu.groups()[1:])), "Incomplete Metal frame accounting")
    print(f"PASS AppKit {'fullscreen' if fullscreen else 'window'} with Linux Bash and {filesystem}")


if __name__ == "__main__":
    check(False)
    check(True)
