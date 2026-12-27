import os
import re
import sys
import tempfile
import time
from pathlib import Path

from desktop_session import SIZE, WIDTH, captures, desktop, digest, dismiss, require, root_image
from applications import available
from private_bus import session_bus
from session import command_stream, session_owner, shared_root

COUNT = 12


def command(channel, line):
    channel.sendall(line + b"; echo command-exited=$?\n")
    answer = bytearray()
    deadline = time.monotonic() + 90
    while not re.search(rb"command-exited=\d+\n$", answer):
        require(len(answer) < 131072 and time.monotonic() < deadline, "Incomplete Vulkan command")
        block = channel.recv(16384)
        require(block, "Vulkan command stream closed early")
        answer.extend(block)
    require(answer.endswith(b"command-exited=0\n"), f"{line!r} failed {answer[-600:]!r}")
    return bytes(answer)


def drawing(frames, first):
    count = os.fstat(frames.fileno()).st_size // SIZE
    samples = set()
    for i in range(first, count):
        frame = os.pread(frames.fileno(), SIZE - 16, i * SIZE + 16)
        require(len(frame) == SIZE - 16, "Incomplete Vulkan frame")
        region = b"".join(frame[4 * (WIDTH * y + 64):4 * (WIDTH * y + 456)] for y in range(150, 610, 3))
        if region.count(b"\xff\xff\xff\xff") < 20:
            continue
        blue = sum(b > 70 and b > r + 24 and g > r + 20
                   for b, g, r in zip(region[::16], region[1::16], region[2::16]))
        if blue > 5000 and len(set(memoryview(region).cast("I"))) > 150:
            samples.add(region)
    require(len(samples) >= 3, f"Only {len(samples)} distinct Vulkan cube images reached Niri")
    print(f"PASS {len(samples)} distinct Vulkan cube images in the compositor")


def run(path, *args):
    commands = [[*args[:-3], Path(name).resolve()] for name in args[-3:]]
    compositor, bash, daemon = commands
    if sys.platform == "darwin":
        os.environ["LINXNU_METAL_UPLOAD"] = "required"
    require("vkcube" in available(bash), "Vulkan client missing from the application list")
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
                    first = os.fstat(frames.fileno()).st_size // SIZE
                    cube = command(channel, f"vkcube --wsi wayland --c {COUNT}".encode())
                    require(b"Selected GPU" in cube, "Vulkan device not selected")
                    channel.sendall(b'test "$USER:$PWD" = linxnu:/home/linxnu && exit 32; exit 33\n')
                    require(shell.wait(timeout=30) == 32 and niri.poll() is None, "Bash or Niri stopped after Vulkan")
                drawing(frames, first)
        finally:
            log = os.pread(errors.fileno(), 1 << 20, 0)
            sys.stderr.buffer.write(log[:16384])
        device = re.search(rb"Vulkan rendering on ([^\r\n]+)", log)
        require(device and device[1] in info and device[1] in cube, "Vulkan device changed between clients")
        if sys.platform == "darwin":
            require(log.count(b"Linux Vulkan dispatch through @executable_path/libMoltenVK.dylib") == 2 and
                    b"type: Cpu" not in cube, "Missing Metal Vulkan device")
            imported = re.findall(rb"Niri Metal transfers (\d+) snapshots, (\d+) pools, (\d+) BGRA bytes", log)
            require(len(imported) == 1 and int(imported[0][0]) == COUNT and int(imported[0][1]) >= 2 and
                    int(imported[0][2]) > 0, "Metal did not import every Vulkan frame")
            print(f"PASS Niri imported all {COUNT} Vulkan frames on Metal, {int(imported[0][2])} BGRA bytes")
        else:
            require(b"llvmpipe" in device[1], "Expected the Mesa lavapipe reference device")
        require(f"Wayland Vulkan {COUNT} submitted, {COUNT} released at ".encode() in log and
                sum(map(int, re.findall(rb"Vulkan transferred (\d+) frames", log))) == COUNT,
                "Vulkan submissions, transfers and releases did not match")
        require(log.count(b" unmounted, ") == 1 and digest(path) == before, "The Vulkan test image changed")
        print(f"PASS installed ARM64 vulkaninfo, vkcube and Bash, {COUNT} frames on {device[1].decode()}")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
