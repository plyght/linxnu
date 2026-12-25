import hashlib
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

WIDTH, HEIGHT = 1024, 768
CONFIG = b"""workspace "One"
xwayland-satellite { off; }
binds {
    Ctrl+F11 { focus-workspace 2; }
    Mod+Q { close-window; }
    Mod+Space { toggle-overview; }
    Mod+Slash { show-hotkey-overlay; }
    Mod+1 { focus-workspace 1; }
    Mod+2 { focus-workspace 2; }
    Mod+F { maximize-column; }
    Mod+Shift+F { fullscreen-window; }
    Mod+H { focus-column-left; }
    Mod+L { focus-column-right; }
    Mod+J { focus-window-down; }
    Mod+K { focus-window-up; }
    Mod+Shift+E { quit; }
}
"""


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def check_frame(data):
    require(len(data) == WIDTH * HEIGHT * 4 + 16, f"Unexpected frame length {len(data)}")
    require(struct.unpack_from("<4I", data) == (WIDTH, HEIGHT, 0, 1), "Wrong frame geometry or format")
    pixels = memoryview(data)[16:].cast("I")
    require(all(v >> 24 == 255 for v in pixels), "Unexpected transparency")
    colors = len(set(pixels))
    ink = [sum((v & 255) > 160 and (v >> 16 & 255) > 160
               for v in pixels[y * WIDTH:(y + 1) * WIDTH]) for y in range(HEIGHT)]
    rows = sum(n >= 12 for n in ink)
    lines = sum(a == 0 and b > 0 for a, b in zip(ink, ink[1:]))
    require(colors > 150 and rows > 130 and lines >= 16 and 6500 < sum(ink) < 18000,
            f"Missing text in Niri overlay, {colors} colors, {rows} rows, {lines} lines, {sum(ink)} pixels")
    print(f"PASS Arch Niri overlay, {WIDTH}x{HEIGHT}, {colors} colors, {sum(ink)} bright pixels, "
          f"SHA256 {hashlib.sha256(data).hexdigest()}")


def main(mode, *args):
    require(mode in ("linux", "metal"), "Expected linux or metal")
    command = [*args[:-1], Path(args[-1]).resolve(), "--ram-file", "config.kdl", "--", "--config", "config.kdl"]
    with tempfile.TemporaryDirectory() as directory:
        result = subprocess.run(command, input=CONFIG, cwd=directory, capture_output=True, timeout=90)
        sys.stderr.buffer.write(result.stderr)
        require(result.returncode == 0, f"Compositor exited with status {result.returncode}")
        require(not list(Path(directory).iterdir()), "Host directory changed")
    for expected in (b"starting version 26.04", b'loaded config from "config.kdl"',
                     b"listening on Wayland socket:", b"IPC listening on:",
                     b"Wayland GLES renderer " + (b"ANGLE Metal Renderer" if mode == "metal" else b"softpipe"),
                     b"Wayland GPU buffers 1 submitted, 1 released, 1 callbacks, 1 peak in flight",
                     b"Niri display server=0 frames=1", b"EGL_EXT_platform_wayland display and window"):
        require(expected in result.stderr, f"Missing {expected!r}")
    check_frame(result.stdout)


if __name__ == "__main__":
    main(*sys.argv[1:])
