import os
import re
import sys
import tempfile
import time

from desktop_commands import type_line
from launch import BUILD, running, workstation
from selection_text import exchange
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


def close_window(state):
    require(all(process.poll() is None for process in state[2:]), "Desktop stopped before window close")
    state[1].sendall(b"C")
    deadline = time.monotonic() + 10
    while running(*state):
        require(time.monotonic() < deadline, "AppKit did not request a clean window close")
    require(all(process.poll() is None for process in state[2:]), "Desktop exited without an AppKit close request")


def check_window(state, errors, fullscreen, *, motion=0, home=False):
    wait_window(state, errors, fullscreen)
    session, _, niri, panel, shell = state
    if motion:
        from nested import send_input
        limit = time.monotonic() + motion
        sent = 0
        while time.monotonic() < limit:
            require(all(proc.poll() is None for proc in (niri, panel, shell)), "Desktop stopped during pointer motion")
            send_input(session.seat, ((3, 70 + (sent*13) % 300, 90 + (sent*5) % 200),))
            sent += 1
            time.sleep(1/120)
        print(f"Sent {sent} pointer events over {motion} seconds of fullscreen operation")
    check = "test -f /etc/xdg/niri/config.kdl"
    if home:
        check += (' && test "$UID" = 1100 && test "$USER" = linxnu && test "$HOME" = /home/linxnu'
                  ' && test "$PWD" = "$HOME" && test "$(cat installed-note)" = "existing home document"')
    type_line(session.seat, check + " && exit $((7*3)); exit 22")
    require(shell.wait(timeout=20) == 21 and not running(*state),
            "Linux Bash did not receive the expression")
    require(niri.poll() is None and panel.poll() is None, "A desktop process stopped early")


def check_log(log, fullscreen, filesystem):
    from window import delivery_report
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
    require(frames and gpu and int(gpu[1]) >= 2 and int(gpu[1]) == sum(map(int, gpu.groups()[1:])),
            "Incomplete Metal frame accounting")
    hidden, _ = delivery_report(log, int(gpu[1]), os.environ.get("LINXNU_EAGER_PRESENT", "1") == "1")
    require(int(frames[1]) == int(gpu[1]) + hidden, "Niri and Metal frame counts differ")
    print(f"PASS AppKit {'fullscreen' if fullscreen else 'window'} with Linux Bash, verified {width}x{height} drawable and {filesystem}")


def check_timing(log, minimum=2):
    from window import delivery_report, pacing_report
    counts = re.findall(rb"^Metal submitted (\d+), shown (\d+), dropped \d+, unreported \d+, "
                        rb"idle ticks (\d+), no drawable (\d+)$", log, re.MULTILINE)
    require(len(counts) == 1, "Missing fullscreen timing counts")
    submitted, shown, idle, timeouts = map(int, counts[0])
    require(submitted >= minimum, "Too few frames in fullscreen session")
    _, bypassed = delivery_report(log, submitted, os.environ.get("LINXNU_EAGER_PRESENT", "1") == "1")
    pacing_report(log, submitted, shown, idle, timeouts, bypassed)


def check(fullscreen):
    filesystem = "btrfs-16" if fullscreen else "ext4"
    root = BUILD / "desktop-roots" / (filesystem + ".img")
    before = digest(root)
    with tempfile.TemporaryFile() as errors:
        try:
            with workstation(filesystem, fullscreen, errors, verify_drawable=True, clipboard=not fullscreen) as state:
                require((state[0].clipboard is None) == fullscreen, "Unexpected clipboard access")
                if not fullscreen:
                    exchange(state[0], state[0].clipboard)
                    print("PASS AppKit opt-in Wayland clipboard session with private text", flush=True)
                check_window(state, errors, fullscreen, motion=6 if fullscreen else 0)
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:16384])
    require(digest(root) == before and log.count(b" unmounted, ") == 1, "Unclean Linux filesystem shutdown")
    check_log(log, fullscreen, filesystem)
    if fullscreen:
        check_timing(log, minimum=60)
    else:
        require(b"Pacing display links" not in log, "Idle pacing measurement active by default")


if __name__ == "__main__":
    os.environ.pop("LINXNU_PACING", None)
    os.environ.pop("LINXNU_EAGER_PRESENT", None)
    check(False)
    os.environ["LINXNU_PACING"] = "1"
    check(True)
