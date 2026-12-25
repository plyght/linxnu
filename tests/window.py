import os
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from winit import CLIENT_CONFIG, require

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from session import desktop


def appkit(executable):
    command = [executable, "--window-check", "--ram-file", "config.kdl", "--", "--config", "config.kdl"]
    with tempfile.TemporaryDirectory() as work:
        result = subprocess.run(command, cwd=work, input=CLIENT_CONFIG, capture_output=True, timeout=70)
    sys.stderr.buffer.write(result.stderr[:16384])
    require(result.returncode == 0 and not result.stdout, f"AppKit window failed with status {result.returncode}")
    require(b"PASS AppKit direct Metal desktop at two window sizes" in result.stderr and
            b"ANGLE Metal Renderer" in result.stderr, "Missing direct presentation or window resize")
    print("PASS AppKit displayed the hosted compositor, resized and closed without exporting framebuffer data")


def frame(frames, niri, offset, expected):
    deadline = time.monotonic() + 18
    while time.monotonic() < deadline:
        require(niri.poll() is None, "Niri stopped during window resize")
        header = os.pread(frames.fileno(), 16, offset)
        if len(header) == 16:
            w, h, fmt, scale = struct.unpack("<4I", header)
            require(0 < w <= 1024 and 0 < h <= 768 and fmt == 0 and scale == 1, "Unexpected surface")
            length = w*h*4
            if os.fstat(frames.fileno()).st_size >= offset + 16 + length:
                offset += 16 + length
                if (w, h) != expected:
                    continue
                pixels = os.pread(frames.fileno(), length, offset - length)
                require(len(pixels) == length and len(set(memoryview(pixels).cast("I"))) > 20, "Blank window")
                return offset
        time.sleep(0.02)
    raise TimeoutError(f"Niri failed to resize to {expected}")


def resize(command):
    sizes = ((1024, 768), (960, 640), (720, 480), (1024, 768))
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            with desktop(command, cwd, CLIENT_CONFIG, frames, errors) as (session, niri):
                offset = 0
                for w, h in sizes:
                    if offset:
                        session.seat.sendall(struct.pack("<qqHHi", int(time.monotonic()), 0, 5, w, h))
                    offset = frame(frames, niri, offset, (w, h))
                    output = session.request("Outputs")["Outputs"]["winit"]
                    mode = output["modes"][output["current_mode"]]
                    require((mode["width"], mode["height"]) == (w, h), "Mode disagrees with frame")
                    print(f"PASS live Niri window {w}x{h} at {mode['refresh_rate']} mHz")
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:8192])
        require(b"Wayland rendered at 4 negotiated sizes" in log, "EGL buffers did not follow the window")


if __name__ == "__main__":
    binary = Path(sys.argv[-1]).resolve()
    resize([*sys.argv[2:-1], binary])
    if sys.argv[1] == "metal":
        appkit(binary)
