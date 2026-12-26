import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

WIDTH, HEIGHT = 1024, 768
POSITIONS = ((65, 80), (820, 610))
SIZE = 16 + WIDTH * HEIGHT * 4
CONFIG = (Path(__file__).resolve().parents[1] / "loader/niri.kdl").read_bytes()
CLIENT_CONFIG = CONFIG + b"""animations { off; }
hotkey-overlay { skip-at-startup; }
"""


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def same_text_pixels(left, right):
    if len(left) != len(right) or not left or len(left) % 4:
        return False
    if left == right:
        return True
    count = 0
    for i, (a, b) in enumerate(zip(left, right)):
        if a != b:
            count += 1
            if i % 4 == 3 or abs(a - b) != 1 or count > 12:
                return False
    return True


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


def message(stream):
    data = stream.readline(65537)
    require(len(data) <= 65536 and data.endswith(b"\n"), f"Invalid Niri IPC message {data[:128]!r}")
    return json.loads(data)


def receive(control, expected):
    tag, files, flags, _ = socket.recv_fds(control, 1, 2)
    require(tag == expected and len(files) == 2 and not flags & socket.MSG_CTRUNC, f"Missing channel {expected!r}")
    return files


def client_window(control, stream, client, directory, errors):
    display, pools = receive(control, b"W")
    with socket.socket(fileno=display) as first, socket.socket(fileno=pools) as second, \
            subprocess.Popen(client, cwd=directory, stdin=first, stdout=second, stderr=errors) as child:
        first.close()
        second.close()
        try:
            for _ in range(128):
                event = message(stream)
                if "WindowOpenedOrChanged" not in event:
                    continue
                window = event["WindowOpenedOrChanged"]["window"]
                require(window["title"] == "simple-shm" and window["app_id"] == "org.freedesktop.weston.simple-shm",
                        "Wrong client connected to hosted Niri")
                if window["is_focused"]:
                    break
            else:
                raise ValueError("No focus event for Weston")
            require(child.wait(timeout=40) == 0, "Weston exited uncleanly")
            print("PASS hosted Niri focused a separate adapted ARM64 Weston client")
        finally:
            if child.poll() is None:
                child.kill()


def move_pointer(channel, frames):
    for count, (x, y) in enumerate(POSITIONS, 2):
        ns = time.monotonic_ns()
        channel.sendall(struct.pack("<qqHHi", ns // 10**9, ns // 1000 % 10**6, 3, x, y))
        deadline = time.monotonic() + 15
        while os.fstat(frames.fileno()).st_size < count * SIZE:
            require(time.monotonic() < deadline, f"No repaint after pointer moved to {(x, y)}")
            time.sleep(0.01)


def check_pointer(frames):
    before = memoryview(frames[0])[16:].cast("I")
    for (x, y), frame in zip(POSITIONS, frames[1:]):
        after = memoryview(frame)[16:].cast("I")
        old = new = 0
        for i, (a, b) in enumerate(zip(before, after)):
            if a == b:
                continue
            row, col = divmod(i, WIDTH)
            if abs(col-WIDTH//2) < 32 and abs(row-HEIGHT//2) < 32:
                old += 1
            elif abs(col-x) < 32 and abs(row-y) < 32:
                new += 1
            else:
                raise ValueError(f"Unexpected change outside the cursor at {(col, row)}")
        require(min(old, new) > 100, f"Missing rendered cursor at {(x, y)}")
        print(f"PASS hosted Niri moved its cursor to {(x, y)}")


def exercise(control, client, directory, errors, pointer_frames):
    control.settimeout(45)
    files = receive(control, b"I")
    with socket.socket(fileno=files[0]) as ipc, socket.socket(fileno=files[1]) as keyboard:
        ipc.settimeout(20)
        keyboard.settimeout(5)
        ipc.sendall(b'"EventStream"\n')
        with ipc.makefile("rb") as stream:
            require(message(stream) == {"Ok": "Handled"}, "Could not follow Niri events")
            for _ in range(64):
                event = message(stream)
                if "WorkspacesChanged" in event:
                    spaces = event["WorkspacesChanged"]["workspaces"]
                    break
            else:
                raise ValueError("Missing Niri workspace list")
            require(any(w["idx"] == 1 and w["is_focused"] for w in spaces), "Wrong starting workspace")
            if pointer_frames is not None:
                return move_pointer(keyboard, pointer_frames)
            if client:
                return client_window(control, stream, client, directory, errors)
            target, = [w["id"] for w in spaces if w["idx"] == 2 and not w["is_active"]]
            for code, value in ((29, 1), (87, 1), (87, 0), (29, 0)):
                ns = time.monotonic_ns()
                keyboard.sendall(struct.pack("<qqHHi", ns // 10**9, ns // 1000 % 10**6, 1, code, value))
            for _ in range(64):
                event = message(stream)
                if "WorkspaceActivated" in event:
                    require(event["WorkspaceActivated"] == {"id": target, "focused": True},
                            "Ctrl+F11 activated the wrong workspace")
                    print("PASS hosted Niri confirmed keyboard focus moved to workspace 2")
                    return
            raise ValueError("Missing workspace change after keyboard shortcut")


def capture(command, directory, client, pointer, image=None):
    with tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors, \
            tempfile.TemporaryFile() as config:
        host, guest = socket.socketpair()
        channel = "--client-fd" if client else "--control-fd"
        args = [*command, channel, str(guest.fileno())]
        fds = [guest.fileno()]
        env = None
        if image is None:
            config.write(CLIENT_CONFIG if client or pointer else CONFIG)
            config.seek(0)
            args.extend(["--ram-file", "config.kdl", "--"])
        else:
            fds.append(image.fileno())
            env = dict(os.environ, LINXNU_SAMPLE_FD=str(image.fileno()))
        args.extend(["--config", "config.kdl"])
        with host, guest, subprocess.Popen(args, pass_fds=fds, cwd=directory, stdin=config, env=env,
                                            stdout=frames, stderr=errors) as process:
            guest.close()
            try:
                exercise(host, client, directory, errors, frames if pointer else None)
                status = process.wait(timeout=40)
                require(status == 0, f"Compositor exited with status {status}")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                errors.seek(0)
                log = errors.read(1 << 20)
                if len(log) <= 32768:
                    sys.stderr.buffer.write(log)
                else:
                    sys.stderr.buffer.write(log[:24576] + b"\nLog truncated\n" + log[-8192:])
        frames.seek(0)
        return frames.read(3 * SIZE + 1), log


def run(mode, command, client, pointer=False, image=None):
    with tempfile.TemporaryDirectory() as directory:
        data, log = capture(command, directory, client, pointer, image)
        require(not list(Path(directory).iterdir()), "Host directory changed")
    for expected in (b"starting version 26.04", b'loaded config from "config.kdl"',
                     b"listening on Wayland socket:", b"IPC listening on:",
                     b"Wayland GLES renderer ", b"ANGLE Metal Renderer" if mode == "metal" else b"softpipe",
                     b"Niri display server=0 frames=3", b"EGL_EXT_platform_wayland display and window"):
        require(expected in log, f"Missing {expected!r}")
    require(re.search(rb"Wayland GPU buffers ([345]) submitted, \1 released, \1 callbacks, [12] peak in flight", log),
            "Incomplete release, callback or buffer queue overflow")
    require(len(data) == 3 * SIZE, "Expected three complete frames")
    frames = [data[i:i+SIZE] for i in range(0, 3*SIZE, SIZE)]
    require(all(struct.unpack_from("<4I", frame) == (WIDTH, HEIGHT, 0, 1) for frame in frames), "Wrong frame format")
    if pointer:
        check_pointer(frames)
    elif client:
        require(b"simple-shm exiting" in log and re.search(rb"Wayland client shared [1-9]\d* pools", log),
                "Missing client shutdown or buffer sharing")
        for before, after in zip(frames, frames[1:]):
            a, b = (memoryview(frame)[16:].cast("I") for frame in (before, after))
            changed = sum(x != y for x, y in zip(a, b))
            require(changed > 2048 and len(set(b)) > 64, f"Missing animated Weston content, {changed} pixels changed")
            print(f"PASS Weston repaint, {changed} pixels changed")
    else:
        check_frame(frames[0])
        require(frames[0] != frames[-1], "No repaint after switching workspaces")
    return log


def main(mode, *args):
    require(mode in ("linux", "metal"), "Expected linux or metal")
    command = [*args[:-2], Path(args[-2]).resolve()]
    client = [*args[:-2], Path(args[-1]).resolve()]
    for option, fd in (("--control-fd", "1"), ("--client-fd", "-1"), ("--control-fd", "3.0")):
        result = subprocess.run([*command, option, fd], stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        require(result.returncode == 64 and not result.stdout, "Accepted invalid control channel")
    run(mode, command, None)
    run(mode, command, client)
    run(mode, command, None, pointer=True)


if __name__ == "__main__":
    main(*sys.argv[1:])
