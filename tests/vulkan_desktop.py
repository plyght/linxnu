import os
import re
import select
import sys
import tempfile
import time
from pathlib import Path

from desktop_session import HEIGHT, WIDTH, captures, desktop, digest, dismiss, require, root_image, send_input, triangle
from applications import available
from private_bus import session_bus
from session import command_stream, session_owner, shared_root

MIN_CUBE_FRAMES = 12
MIN_GEAR_FRAMES = 5


def command(channel, line, active=None):
    channel.sendall(line + b"; echo command-exited=$?\n")
    answer = bytearray()
    deadline = time.monotonic() + 90
    finished = re.compile(rb"command-exited=\d+\n$")

    def progress():
        require(len(answer) < 131072 and time.monotonic() < deadline, f"Incomplete {line!r} command")
        block = channel.recv(min(16384, 131072 - len(answer)))
        require(block, f"{line!r} stream closed early {answer[-600:]!r}")
        answer.extend(block)

    def running():
        while select.select([channel], [], [], 0)[0]:
            progress()
            require(not finished.search(answer), f"{line!r} exited before rendering {answer[-600:]!r}")

    if active is not None:
        active(running)
    while not finished.search(answer):
        progress()
    require(answer.endswith(b"command-exited=0\n"), f"{line!r} failed {answer[-600:]!r}")
    return bytes(answer)


def drawing(session, frames, niri, running):
    deadline = time.monotonic() + 60
    samples = set()
    for frame in captures(frames, niri, fresh=True, latest=True, check=running):
        running()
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


def closed(session, frames, niri, background):
    deadline = time.monotonic() + 15
    for frame in captures(frames, niri, latest=True):
        if frame.count(background) > WIDTH * HEIGHT - 1024 and session.request("Windows")["Windows"] == []:
            return
        require(time.monotonic() < deadline, "Previous Vulkan window still present")


def linked(session, frames, niri, running):
    app = None
    for index in range(3):
        if index:
            send_input(session.seat, ((1, 87, 1), (1, 87, 0)))
        stream = captures(frames, niri, fresh=True, latest=True, check=running)
        widths = set()
        deadline = time.monotonic() + 60
        for frame in stream:
            running()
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


def gears(session, frames, niri, running, name):
    deadline = time.monotonic() + 60
    samples = set()
    for frame in captures(frames, niri, fresh=True, latest=True, check=running):
        running()
        require(time.monotonic() < deadline, f"Only {len(samples)} moving gear images from {name}")
        region = b"".join(frame[4 * (WIDTH * y + 32):4 * (WIDTH * y + 456)] for y in range(144, 624, 3))
        red = green = blue = 0
        for b, g, r in zip(region[::16], region[1::16], region[2::16]):
            red += r > 95 and g < 80 and b < 80
            green += g > 95 and r < 80 and b < 80
            blue += b > 95 and r < 80 and g < 80
        if min(red, green, blue) < 350:
            continue
        samples.add(region)
        if len(samples) >= MIN_GEAR_FRAMES:
            window, = session.request("Windows")["Windows"]
            require(window["app_id"] == name and window["is_focused"], f"Expected the active {name} window")
            session.request({"Action": {"CloseWindow": {"id": window["id"]}}})
            print(f"PASS {len(samples)} distinct frames with red, green and blue gears in {name}", flush=True)
            return


def run(path, *args):
    commands = [[*args[:-3], Path(name).resolve()] for name in args[-3:]]
    compositor, bash, daemon = commands
    if sys.platform == "darwin":
        os.environ["LINXNU_METAL_UPLOAD"] = "required"
    require({"vkcube", "weston-simple-vulkan", "es2gears_wayland", "vkgears"} <= set(available(bash)),
            "Missing a graphics client from the application list")
    before = digest(path)
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            with root_image(path) as image, shared_root(bash, image, cwd, errors, user="linxnu") as root, session_bus(
                    daemon, cwd, errors, identity=session_owner(root, "linxnu")) as bus, desktop(
                    compositor, cwd, None, frames, errors, root=root) as (session, niri):
                stream = captures(frames, niri)
                background = dismiss(session, stream, next(stream))[:4]
                with command_stream(bash, root, cwd, errors, bus=bus, compositor=session) as (channel, shell):
                    channel.settimeout(90)
                    info = command(channel, b"vulkaninfo --summary")
                    require(b"Vulkan Instance Version:" in info and b"VK_KHR_wayland_surface" in info and
                            b"deviceName" in info, "No Vulkan device or Wayland extension")
                    cube = command(channel, b"vkcube --wsi wayland", lambda live: drawing(session, frames, niri, live))
                    require(b"Selected GPU" in cube, "Vulkan device not selected")
                    closed(session, frames, niri, background)
                    result = command(channel, b"weston-simple-vulkan", lambda live: linked(session, frames, niri, live))
                    require(b"simple-vulkan exiting" in result, "Weston did not close the Vulkan window")
                    closed(session, frames, niri, background)
                    egl = command(channel, b"es2gears_wayland", lambda live: gears(session, frames, niri, live, "es2gears"))
                    require(b"EGL_VERSION" in egl, "Missing Mesa EGL context")
                    closed(session, frames, niri, background)
                    vk = command(channel, b"vkgears -info -size 480x480",
                                 lambda live: gears(session, frames, niri, live, "vkgears"))
                    closed(session, frames, niri, background)
                    channel.sendall(b'test "$USER:$PWD" = linxnu:/home/linxnu && exit 32; exit 33\n')
                    require(shell.wait(timeout=30) == 32 and niri.poll() is None, "Bash or Niri stopped after Vulkan")
        finally:
            log = os.pread(errors.fileno(), 1 << 20, 0)
            sys.stderr.buffer.write(log[:16384])
            if len(log) > 16384:
                sys.stderr.buffer.write(log[max(16384, len(log) - 4096):])
        device, other, mesa = re.findall(rb"Vulkan rendering on ([^\r\n]+)", log)
        require(device == other == mesa and device in info and device in cube and device in vk,
                "Vulkan device changed between clients")
        counts = re.findall(rb"Wayland Vulkan (\d+) submitted, (\d+) released at ", log)
        minimum = (MIN_CUBE_FRAMES, 6, MIN_GEAR_FRAMES)
        total = sum(int(sent) for sent, _ in counts)
        require(len(counts) == len(minimum) and all(sent == done and int(sent) >= limit
                                                   for (sent, done), limit in zip(counts, minimum)) and
                sum(map(int, re.findall(rb"Vulkan transferred (\d+) frames", log))) == total,
                "Vulkan submissions, transfers and releases did not match")
        (sent, released), = re.findall(rb"Wayland EGL shared buffers (\d+) submitted, (\d+) released,", log)
        require(sent == released and int(sent) >= MIN_GEAR_FRAMES, "Mesa EGL did not release all its buffers")
        if sys.platform == "darwin":
            require(log.count(b"Linux Vulkan dispatch through @executable_path/libMoltenVK.dylib") == 4 and
                    b"type: Cpu" not in cube, "Missing Metal Vulkan device")
            require(re.findall(rb"App Metal shared memory (\d+) GPU transfers, (\d+) CPU copies,", log) == [(sent, b"0")],
                    "OpenGL ES gears did not transfer every frame on the GPU")
            combined = total + int(sent)
            imported = re.findall(rb"Niri Metal transfers (\d+) snapshots, (\d+) pools, (\d+) BGRA bytes", log)
            require(len(imported) == 1 and int(imported[0][0]) == combined and int(imported[0][1]) >= 4 and
                    int(imported[0][2]) > 0, "Metal did not import every Vulkan and EGL frame")
            print(f"PASS Niri imported all {combined} Vulkan and EGL frames on Metal, {int(imported[0][2])} BGRA bytes")
        else:
            require(b"llvmpipe" in device, "Expected the Mesa lavapipe reference device")
        require(log.count(b" unmounted, ") == 1 and digest(path) == before, "The Vulkan test image changed")
        print(f"PASS installed ARM64 vulkaninfo, vkcube, Weston Vulkan, Mesa gears and Bash, "
              f"{total} Vulkan frames on {device.decode()}, {int(sent)} EGL frames")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
