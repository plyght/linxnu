import contextlib
import os
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from winit import CLIENT_CONFIG, require

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from session import desktop, endpoints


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


def events(stream, callback):
    while True:
        header = stream.read(8)
        require(len(header) == 8, "Niri closed the output stream")
        obj, opcode, size = struct.unpack("<IHH", header)
        require(size >= 8 and size % 4 == 0, "Invalid Wayland packet")
        data = stream.read(size - 8)
        require(len(data) == size - 8 and (obj, opcode) != (1, 0), "Wayland error")
        if obj == callback and opcode == 0:
            return
        yield obj, opcode, data


@contextlib.contextmanager
def observer(session):
    session.channel.sendall(b"W")
    display, allocator = endpoints(session.channel, b"W", 2)
    with display, allocator, display.makefile("rb") as stream:
        display.settimeout(15)
        display.sendall(struct.pack("<IHHI", 1, 1, 12, 2) + struct.pack("<IHHI", 1, 0, 12, 3))
        names = [struct.unpack_from("<I", data)[0] for obj, op, data in events(stream, 3)
                 if (obj, op) == (2, 0) and data[8:18] == b"wl_output\0"]
        require(len(names) == 1, "Expected one Wayland output")
        display.sendall(struct.pack("<IHHII12sII", 2, 0, 36, names[0], 10, b"wl_output", 2, 4))

        def mode(callback):
            display.sendall(struct.pack("<IHHI", 1, 0, 12, callback))
            current = None
            for obj, op, data in events(stream, callback):
                if (obj, op) == (4, 1):
                    flags, w, h, rate = struct.unpack("<Iiii", data)
                    if flags & 1:
                        current = (w, h, rate)
            return current

        yield mode


def resize(command, rate, image=None):
    config = CLIENT_CONFIG if image is None else None
    sizes = ((1024, 768), (960, 640), (720, 480), (1024, 768))
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            with desktop(command, cwd, config, frames, errors, image) as (session, niri), observer(session) as read_mode:
                offset = 0
                for callback, (w, h) in enumerate(sizes, 5):
                    if offset:
                        session.seat.sendall(struct.pack("<qqHHi", int(time.monotonic()), 0, 5, w, h))
                    offset = frame(frames, niri, offset, (w, h))
                    output = session.request("Outputs")["Outputs"]["winit"]
                    mode = output["modes"][output["current_mode"]]
                    require(not output["vrr_enabled"] and not output["vrr_supported"], "Unexpected VRR claim")
                    require((mode["width"], mode["height"], mode["refresh_rate"]) == (w, h, rate),
                            f"Niri IPC mode disagrees with requested output: {mode}")
                    delivered = read_mode(callback)
                    require(delivered == (w, h, rate), f"Unexpected wl_output mode {delivered}")
                    print(f"PASS Niri IPC and wl_output mode {w}x{h} at {rate} mHz")
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:8192])
        require(b"Wayland rendered at 4 negotiated sizes" in log, "EGL buffers did not follow the window")


if __name__ == "__main__":
    binary = Path(sys.argv[-1]).resolve()
    command = [*sys.argv[2:-1], binary]
    for flags in ([], ["119"], ["120.0"]):
        result = subprocess.run([*command, "--refresh-hz", *flags], timeout=10,
                                stdin=subprocess.DEVNULL, capture_output=True)
        require(result.returncode == 64 and not result.stdout, "Accepted an invalid output rate")
    resize(command, 60000)
    resize([*command, "--refresh-hz", "120"], 120000)
    if sys.argv[1] == "metal":
        appkit(binary)
