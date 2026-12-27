import os
import re
import sys
import tempfile
import time
from pathlib import Path

from desktop_session import HEIGHT, WIDTH, captures, desktop, digest, dismiss, require, root_image, send_input, triangle
from applications import available
from private_bus import session_bus
from session import command_stream, session_owner, shared_root

MIN_CUBE_FRAMES = 12


def command(channel, line, active=None):
    channel.sendall(line + b"; echo command-exited=$?\n")
    if active is not None:
        active()
    answer = bytearray()
    deadline = time.monotonic() + 90
    while not re.search(rb"command-exited=\d+\n$", answer):
        require(len(answer) < 131072 and time.monotonic() < deadline, "Incomplete Vulkan command")
        block = channel.recv(16384)
        require(block, "Vulkan command stream closed early")
        answer.extend(block)
    require(answer.endswith(b"command-exited=0\n"), f"{line!r} failed {answer[-600:]!r}")
    return bytes(answer)


def drawing(session, frames, niri):
    deadline = time.monotonic() + 60
    samples = set()
    for frame in captures(frames, niri, fresh=True, latest=True):
        require(time.monotonic() < deadline, f"Only {len(samples)} distinct Vulkan cube images reached Niri")
        region = b"".join(frame[4 * (WIDTH * y + 64):4 * (WIDTH * y + 456)] for y in range(150, 610, 3))
        if region.count(b"\xff\xff\xff\xff") < 20:
            continue
        blue = sum(b > 70 and b > r + 24 and g > r + 20
                   for b, g, r in zip(region[::16], region[1::16], region[2::16]))
        if blue > 5000 and len(set(memoryview(region).cast("I"))) > 150:
            samples.add(region)
        if len(samples) >= MIN_CUBE_FRAMES:
            window, = session.request("Windows")["Windows"]
            require(window["title"] == "vkcube" and window["is_focused"], "Expected the active Vulkan cube")
            session.request({"Action": {"CloseWindow": {"id": window["id"]}}})
            print(f"PASS {len(samples)} distinct Vulkan cube images in the compositor", flush=True)
            return


def linked(session, frames, niri):
    app = None
    for index in range(3):
        if index:
            send_input(session.seat, ((1, 87, 1), (1, 87, 0)))
        stream = captures(frames, niri, fresh=True, latest=True)
        widths = set()
        deadline = time.monotonic() + 60
        for frame in stream:
            require(time.monotonic() < deadline, "Missing a moving Vulkan triangle after configure")
            width = triangle(frame)
            if width is None:
                continue
            window, = session.request("Windows")["Windows"]
            if app is None:
                app = window
            require(window["id"] == app["id"] and window["app_id"] == "org.freedesktop.weston.simple-vulkan",
                    "Expected the same linked Vulkan client")
            size = window["layout"]["window_size"]
            fullscreen = index == 1
            if size != ([WIDTH, HEIGHT] if fullscreen else app["layout"]["window_size"]):
                continue
            if (frame[:4] == bytes.fromhex("000000ff")) != fullscreen:
                continue
            widths.add(width)
            if len(widths) >= 2:
                print(f"PASS linked Vulkan triangle moving at {size[0]}x{size[1]}", flush=True)
                break
    session.request({"Action": {"CloseWindow": {"id": app["id"]}}})


def run(path, *args):
    commands = [[*args[:-3], Path(name).resolve()] for name in args[-3:]]
    compositor, bash, daemon = commands
    if sys.platform == "darwin":
        os.environ["LINXNU_METAL_UPLOAD"] = "required"
    require({"vkcube", "weston-simple-vulkan"} <= set(available(bash)), "Vulkan client missing from the application list")
    before = digest(path)
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            with root_image(path) as image, shared_root(bash, image, cwd, errors, user="linxnu") as root, session_bus(
                    daemon, cwd, errors, identity=session_owner(root, "linxnu")) as bus, desktop(
                    compositor, cwd, None, frames, errors, root=root) as (session, niri):
                stream = captures(frames, niri)
                dismiss(session, stream, next(stream))
                with command_stream(bash, root, cwd, errors, bus=bus, compositor=session) as (channel, shell):
                    channel.settimeout(90)
                    info = command(channel, b"vulkaninfo --summary")
                    require(b"Vulkan Instance Version:" in info and b"VK_KHR_wayland_surface" in info and
                            b"deviceName" in info, "No Vulkan device or Wayland extension")
                    cube = command(channel, b"vkcube --wsi wayland", lambda: drawing(session, frames, niri))
                    require(b"Selected GPU" in cube, "Vulkan device not selected")
                    result = command(channel, b"weston-simple-vulkan", lambda: linked(session, frames, niri))
                    require(b"simple-vulkan exiting" in result, "Weston did not close the Vulkan window")
                    channel.sendall(b'test "$USER:$PWD" = linxnu:/home/linxnu && exit 32; exit 33\n')
                    require(shell.wait(timeout=30) == 32 and niri.poll() is None, "Bash or Niri stopped after Vulkan")
        finally:
            log = os.pread(errors.fileno(), 1 << 20, 0)
            sys.stderr.buffer.write(log[:16384])
        device, other = re.findall(rb"Vulkan rendering on ([^\r\n]+)", log)
        require(device == other and device in info and device in cube, "Vulkan device changed between clients")
        cube_counts, triangle_counts = re.findall(rb"Wayland Vulkan (\d+) submitted, (\d+) released at ", log)
        total = int(cube_counts[0]) + int(triangle_counts[0])
        require(cube_counts[0] == cube_counts[1] and int(cube_counts[0]) >= MIN_CUBE_FRAMES and
                triangle_counts[0] == triangle_counts[1] and
                int(triangle_counts[0]) >= 6 and sum(map(int, re.findall(rb"Vulkan transferred (\d+) frames", log))) == total,
                "Vulkan submissions, transfers and releases did not match")
        if sys.platform == "darwin":
            require(log.count(b"Linux Vulkan dispatch through @executable_path/libMoltenVK.dylib") == 3 and
                    b"type: Cpu" not in cube, "Missing Metal Vulkan device")
            imported = re.findall(rb"Niri Metal transfers (\d+) snapshots, (\d+) pools, (\d+) BGRA bytes", log)
            require(len(imported) == 1 and int(imported[0][0]) == total and int(imported[0][1]) >= 4 and
                    int(imported[0][2]) > 0, "Metal did not import every Vulkan frame")
            print(f"PASS Niri imported all {total} Vulkan frames on Metal, {int(imported[0][2])} BGRA bytes")
        else:
            require(b"llvmpipe" in device, "Expected the Mesa lavapipe reference device")
        require(log.count(b" unmounted, ") == 1 and digest(path) == before, "The Vulkan test image changed")
        print(f"PASS installed ARM64 vulkaninfo, vkcube, Weston Vulkan and Bash, {total} frames on {device.decode()}")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
