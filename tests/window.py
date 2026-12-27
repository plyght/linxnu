import contextlib
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from winit import CLIENT_CONFIG, CONFIG, require

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from session import desktop, endpoints


def delivery_report(log, submitted, eager):
    rows = re.findall(rb"^Metal hidden frames (\d+), cancelled before submission (\d+), suspended link waits (\d+)$",
                      log, re.MULTILINE)
    require(len(rows) == 1, "Missing hidden frame accounting")
    hidden, skipped, suspended = map(int, rows[0])
    rows = re.findall(rb"^Metal handoff commits (\d+), retried on link (\d+), closing without link (\d+)$",
                      log, re.MULTILINE)
    if eager:
        require(len(rows) == 1, "Missing eager Metal report")
        commits, retries, cancelled = map(int, rows[0])
        require(commits and commits + retries == submitted and suspended + cancelled <= commits,
                "Inconsistent eager Metal submissions")
    else:
        require(not rows and not suspended, "Unexpected eager Metal submissions")
        cancelled = 0
    require(skipped + cancelled <= 1, "Multiple frame cancellations on close")
    return hidden + skipped, suspended + cancelled


def pacing_report(log, submitted, shown, idle, timeouts, bypassed):
    rows = re.findall(rb"^Pacing display links (\d+), sampled (\d+), changed (\d+), held (\d+), unknown (\d+)$",
                      log, re.MULTILINE)
    require(len(rows) == 1, "Missing display link counts")
    ticks, sampled, changed, held, unknown = map(int, rows[0])
    require(ticks + bypassed == submitted + idle + timeouts and changed + held + unknown == sampled == min(ticks, 512),
            "Inconsistent display link counts")
    require(changed <= max(0, shown-1) and (shown or not held), "No presented drawable for link samples")
    retained = min(submitted, 512)
    for name, lower, upper in ((b"link intervals", changed + held, min(ticks, 512)-1),
                               (b"callback intervals", 1, min(ticks, 512)-1),
                               (b"Linux handoff intervals", 1, min(submitted, 512)-1),
                               (b"handoff to encoding", retained, retained),
                               (b"handoff to command completion", retained, retained),
                               (b"Metal GPU duration", 0, retained),
                               (b"handoff to presentation", 0, min(shown, 512))):
        rows = re.findall(rb"^Pacing " + name + rb" (\d+) samples"
                          rb"(?:, p50 (\d+) us, p95 (\d+) us, p99 (\d+) us, longest (\d+) us)?$", log, re.MULTILINE)
        require(len(rows) == 1, "Missing pacing distribution")
        count, *times = rows[0]
        require(lower <= int(count) <= upper and bool(int(count)) == bool(times[0]), "Invalid pacing sample count")
        if times[0]:
            values = list(map(int, times))
            require(values == sorted(values), "Pacing percentiles out of order")


def metal_report(log, eager, timing, summary=None):
    def fields(pattern):
        rows = re.findall(pattern, log, re.MULTILINE)
        require(len(rows) == 1, f"Expected a single Metal report matching {pattern!r}")
        return tuple(map(int, rows[0])) if isinstance(rows[0], tuple) else (int(rows[0]),)

    completed, w, h, rw, rh, resized = fields(
        rb"^PASS AppKit completed (\d+) Metal commands at (\d+)x(\d+) and (\d+)x(\d+), resized at command (\d+)$")
    require(min(w, h, rw, rh) > 0 and (w, h) != (rw, rh) and resized > 1 and completed == resized + 24,
            "Missing successful commands at both window sizes or incomplete cursor sequence")
    hidden, bypassed = delivery_report(log, completed, eager)
    require(f"Niri display server=0 frames={completed + hidden}\n".encode() in log, "Niri and Metal frame counts differ")
    if not timing:
        require(hidden > 0, "Missing hidden-window test")
        require(b"AppKit requested a Linux redraw after restoring the window" in log,
                "Missing redraw request when the hidden window returned")
    starts, pauses, visibility = fields(
        rb"^AppKit display link starts (\d+), idle pauses (\d+), visibility pauses (\d+)$")
    require(starts >= 2 and pauses > 0 and starts - pauses - visibility in (0, 1),
            "The display link failed to idle and resume or restarted during active delivery")
    print(f"PASS AppKit used {starts} display link starts and {pauses} idle pauses for {completed} frames",
          flush=True)
    submitted, shown, dropped, pending, idle, timeouts = fields(
        rb"^Metal submitted (\d+), shown (\d+), dropped (\d+), unreported (\d+), idle ticks (\d+), no drawable (\d+)$")
    rows = re.findall(rb"^Metal drawable (\d+) (?:presented ([1-9]\d*) us|(dropped|unreported))$", log, re.MULTILINE)
    require(submitted == completed == len(rows) and all(int(row[0]) == i for i, row in enumerate(rows, 1)),
            "Missing or out-of-order drawable report")
    stamps = [int(stamp) if stamp else 0 for _, stamp, _ in rows]
    require((shown, dropped, pending) == (sum(map(bool, stamps)), sum(row[2] == b"dropped" for row in rows),
                                          sum(row[2] == b"unreported" for row in rows)),
            "Drawable counts disagree with presentation timestamps")
    if timing:
        require(idle >= 2 * pauses, "Missing idle callbacks before a display link pause")
        pacing_report(log, submitted, shown, idle, timeouts, bypassed)
    else:
        require(b"Pacing display links" not in log, "Unexpected display link sampling")
    gaps = sorted(b-a for a, b in zip(stamps[resized-1:], stamps[resized:]) if 0 < a < b)
    if summary is not None:
        rates = re.findall(rb"^Window starts at \d+x\d+, display link requests (\d+(?:\.\d{1,3})?) Hz$",
                           log, re.MULTILINE)
        require(len(rates) == 1 and 1 <= float(rates[0]) <= 120, "Invalid AppKit display link request")
        hz = rates[0].decode("ascii")
        count = len(gaps)
        actual = (f"Metal presentation interval, {count} samples, median {gaps[(count-1)//2]/1000:.3f} ms, "
                  f"95th percentile {gaps[(95*count-1)//100]/1000:.3f} ms." if gaps else
                  "Metal presentation interval unavailable. No usable timestamp pairs.")
        lines = summary.decode("ascii").splitlines()
        require(len(lines) == 7 and lines[0] == f"AppKit initially requested {hz} Hz." and
                lines[1] == f"Metal submitted {submitted} frames, {shown} shown, {dropped} dropped, {pending} unreported."
                and lines[5] == actual, "User timing summary disagrees with drawable timestamps")
    skipped = b"SKIP Metal presentation timing" in log
    if not gaps:
        require(skipped and b"Metal presentation intervals" not in log, "Unverified Metal presentation timings")
        return
    timings = fields(rb"^Metal presentation intervals (\d+), p50 (\d+) us, p95 (\d+) us, longest (\d+) us$")
    n = len(gaps)
    require(not skipped and timings == (n, gaps[(n-1)//2], gaps[(95*n-1)//100], gaps[-1]),
            "Metal presentation statistics disagree with drawable timestamps")


def appkit(executable, eager, timing):
    command = [executable, "--window-check", "--ram-file", "config.kdl", "--", "--config", "config.kdl"]
    summary = timing and eager
    if summary:
        command.insert(2, "--timing")
    env = dict(os.environ, LINXNU_PACING=str(int(timing and not summary)))
    if eager is None:
        env.pop("LINXNU_EAGER_PRESENT", None)
    else:
        env["LINXNU_EAGER_PRESENT"] = str(int(eager))
    with tempfile.TemporaryDirectory() as work:
        result = subprocess.run(command, cwd=work, input=CLIENT_CONFIG, capture_output=True, timeout=70, env=env)
    sys.stderr.buffer.write(result.stderr[:16384])
    require(result.returncode == 0 and (summary or not result.stdout),
            f"AppKit window failed with status {result.returncode}")
    require(b"ANGLE Metal Renderer" in result.stderr, "Missing ANGLE Metal renderer")
    metal_report(result.stderr, eager is not False, timing, result.stdout if summary else None)
    mode = "default" if eager is None else str(eager)
    print(f"PASS AppKit rendered two sizes without exporting frames, eager={mode}, timing={timing}", flush=True)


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

        def mode(callback, *, expected_scale=None):
            display.sendall(struct.pack("<IHHI", 1, 0, 12, callback))
            current = scale = None
            for obj, op, data in events(stream, callback):
                if (obj, op) == (4, 1):
                    flags, w, h, rate = struct.unpack("<Iiii", data)
                    if flags & 1:
                        current = (w, h, rate)
                elif (obj, op) == (4, 3):
                    scale, = struct.unpack("<i", data)
            if expected_scale is not None:
                require(scale == expected_scale, f"Expected wl_output scale {expected_scale}, received {scale}")
            return current

        yield mode


def refresh(session, read_mode):
    callback = 9
    for rate in (120000, 59940, 60000):
        expected = (1024, 768, rate)
        session.seat.sendall(struct.pack("<qqHHi", int(time.monotonic()), 0, 7, 0, rate))
        deadline = time.monotonic() + 18
        delivered = None
        while True:
            output = session.request("Outputs")["Outputs"]["winit"]
            mode = output["modes"][output["current_mode"]]
            require(not output["vrr_enabled"] and not output["vrr_supported"], "Unexpected VRR claim")
            current = mode["width"], mode["height"], mode["refresh_rate"]
            delivered = read_mode(callback) or delivered
            callback += 1
            if current == delivered == expected:
                break
            require(time.monotonic() < deadline, f"Expected {expected}, got Niri {current}, Wayland {delivered}")
            time.sleep(0.02)
        print(f"PASS live Niri IPC and wl_output refresh change at 1024x768 to {rate} mHz")


def redraw(session, niri, frames, offset, read_mode):
    deadline = time.monotonic() + 15
    while True:
        time.sleep(0.4)
        if os.fstat(frames.fileno()).st_size == offset:
            break
        require(time.monotonic() < deadline, "Niri did not become idle")
        offset = frame(frames, niri, offset, (1024, 768))
    output = session.request("Outputs")
    windows = session.request("Windows")
    session.seat.sendall(struct.pack("<qqHHi", int(time.monotonic()), 0, 9, 0, 0))
    frame(frames, niri, offset, (1024, 768))
    require(read_mode(9) is None and session.request("Outputs") == output, "Redraw changed the display mode")
    require(session.request("Windows") == windows, "Redraw changed the window layout or focus")
    print("PASS idle Niri redrew the same output without pointer motion or a mode change")


def resize(command, rate, image=None):
    config = CONFIG + b"animations { off; }\n" if image is None else None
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
                if image is None and rate == 60000:
                    refresh(session, read_mode)
                if image is None and rate == 120000:
                    redraw(session, niri, frames, offset, read_mode)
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
        appkit(binary, False, True)
        appkit(binary, True, True)
        appkit(binary, False, False)
        appkit(binary, None, False)
