import array
import hashlib
import io
import os
import re
import struct
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from wayland import GLOBALS, Session, check, message, string, words

URL = "https://deb.debian.org/debian/pool/main/w/weston/weston_14.0.2-1_arm64.deb"
PACKAGE = "712a752afbef1c0b75fd199ed2de87f9c225ffe4f03845bbf601add3df89a5a3"
EXECUTABLE = "b3f64a072dd01a8cfb12a4939c93bb1d95e16fad225a2a936f6918ded39191e2"
WIDTH, HEIGHT = 256, 192
SIZE = 16+WIDTH*HEIGHT*4
SEAT = message(2, 0, 5, string("wl_seat"), 1, 9)


def start_keyboard(session):
    s = session
    s.register()
    s.expect(message(2, 0, 5, string("wl_seat"), 1))
    s.send(b"".join(message(2, 0, name, string(interface), version, name+2)
                    for name, interface, version in GLOBALS[:3])+SEAT)
    s.expect(message(4, 0, 0)+message(4, 0, 1)+message(9, 0, 2))
    s.send(message(9, 1, 10))
    payload = message(10, 0, 0, 0)
    data, control, flags, _ = s.pipe.recvmsg(len(payload), socket.CMSG_SPACE(4), socket.MSG_CMSG_CLOEXEC)
    check(not (flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC)) and len(control) == 1,
          "Missing keyboard keymap descriptor")
    level, kind, fds = control[0]
    check((level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS), "Invalid keymap ancillary data")
    received = array.array("i", fds)
    s.fds.extend(received)
    check(len(received) == 1, "Expected one keyboard descriptor")
    info = os.fstat(received[0])
    check(stat.S_ISREG(info.st_mode) and not info.st_nlink and not info.st_size and
          not os.get_inheritable(received[0]), "Unexpected keyboard keymap backing")
    check(data+s.read(len(payload)-len(data)) == payload, "Wrong keymap type")
    s.send(message(3, 0, 6)+message(5, 2, 7, 6)+message(7, 1, 8)+message(6, 6))
    s.expect(message(8, 0, WIDTH, HEIGHT, 0)+message(7, 0, 1))
    s.send(message(7, 4, 1)+message(3, 0, 11))


def keyboard(program):
    with Session(program) as s:
        s.register()
        s.reject(SEAT)
    for invalid in (message(2, 0, 6, string("linxnu_buffer_manager_v1"), 1, 12),
                    message(9, 1, 12), message(9, 0, 12), message(10, 0), message(11, 6),
                    message(3, 0, 12), message(8, 11, 11)):
        with Session(program, "--keyboard") as s:
            start_keyboard(s)
            s.reject(invalid)
    with Session(program, "--keyboard") as s:
        start_keyboard(s)
        pixels = words(1, 2)
        s.send(message(4, 0, 12, len(pixels))+message(12, 0, 13, 0, 2, 1, 8, 0), s.memory(pixels))
        serial = 3
        for frame in range(1, 8):
            s.send(message(6, 1, 13, 0, 0)+message(6, 6))
            s.output += words(2, 1, 0, 1)+pixels
            s.expect(message(13, 0))
            if frame == 1:
                s.expect(message(10, 1, 2, 6, 0)+message(10, 4, 3, 0, 0, 0, 0))
            if frame in (3, 5, 6):
                ms, key = frame*1000//60, 1 if frame == 6 else 87
                s.expect(message(10, 3, serial+1, ms, key, 1)+message(10, 3, serial+2, ms, key, 0))
                serial += 2
            if frame in (3, 5):
                s.send(message(8, 11, 0) if frame == 3 else message(8, 12))
                serial += 1
                states = words(4, 2) if frame == 3 else words(0)
                s.expect(message(8, 0, WIDTH, HEIGHT, states)+message(7, 0, serial))
                s.send(message(7, 4, serial))
        s.send(message(11, 0))
        s.expect(message(1, 1, 11))
    print("PASS Wayland keyboard descriptor, focus, F11, fullscreen, Escape and rejection paths")


def extract(work):
    archive = work/"weston.deb"
    subprocess.run(["curl", "-qfsSL", "--proto", "=https", "--retry", "2", "--max-time", "90",
                    URL, "-o", archive], check=True)
    check(hashlib.sha256(archive.read_bytes()).hexdigest() == PACKAGE, "Unexpected Debian package")
    tar = subprocess.check_output(["dpkg-deb", "--fsys-tarfile", archive])
    with tarfile.open(fileobj=io.BytesIO(tar), mode="r:") as root:
        binary = root.getmember("./usr/bin/weston-simple-egl")
        check(binary.isfile(), "Expected a regular Weston executable")
        data = root.extractfile(binary).read()
    check(hashlib.sha256(data).hexdigest() == EXECUTABLE, "Unexpected Weston binary")
    exe = work/"weston-simple-egl"
    exe.write_bytes(data)
    exe.chmod(0o700)
    return exe


def split(data, count):
    check(len(data) == SIZE*count, f"Expected {count} complete EGL frames, got {len(data)} bytes")
    frames = []
    for pos in range(0, len(data), SIZE):
        check(data[pos:pos+16] == words(WIDTH, HEIGHT, 0, 1), "Unexpected Wayland buffer metadata")
        frames.append(data[pos+16:pos+SIZE])
    return frames


def reference(server_path, command, resize=False):
    host, guest = socket.socketpair()
    with tempfile.TemporaryDirectory() as tmp, host, guest:
        env = dict(os.environ, WAYLAND_SOCKET=str(guest.fileno()), HOME=tmp, XDG_RUNTIME_DIR=tmp,
                   EGL_PLATFORM="wayland", LIBGL_ALWAYS_SOFTWARE="1", MESA_SHADER_CACHE_DISABLE="true")
        mode = "--resize-reference" if resize else "--reference"
        with subprocess.Popen([server_path, mode], cwd=tmp, stdin=host, stdout=subprocess.PIPE) as server:
            try:
                with subprocess.Popen(command, cwd=tmp, env=env, pass_fds=(guest.fileno(),),
                                      stdin=subprocess.DEVNULL) as client:
                    try:
                        host.close()
                        guest.close()
                        data = server.communicate(timeout=45)[0]
                        check(not client.wait(timeout=10) and not server.returncode, "Linux Mesa session failed")
                        if not resize:
                            split(data, 3)
                        return data
                    finally:
                        if client.poll() is None:
                            client.kill()
            finally:
                if server.poll() is None:
                    server.kill()


def linux(server, dest, runner):
    keyboard(server)
    with tempfile.TemporaryDirectory() as tmp:
        exe = extract(Path(tmp))
        command = [*runner, exe]
        bars = reference(server, [*command, "-v"])
        triangle = reference(server, command)[:SIZE]
        resized = reference(server, [*command, "-v"], True)
        resized_frames(resized)
    check(len(set(split(bars, 3))) == 3, "Expected moving bars")
    colors = split(triangle, 1)[0]
    check(len(set(colors[i:i+4] for i in range(0, len(colors), 4))) > 1024, "Expected shaded triangle")
    dest.write_bytes(bars+triangle+resized)
    print("PASS Debian ARM64 Weston 14.0.2 with stock Mesa Wayland EGL, moving bars and shaded triangle")


def compare(data, expected, triangle):
    frames = split(data, 7)
    alpha = [frame[3] for frame in frames]
    check(all(frame[:3] == bytes(3) for frame in frames) and alpha[:3] == [128]*3 and
          alpha[3] in (128, 255) and alpha[4] == 255 and alpha[5] in (128, 255) and alpha[6] == 128,
          f"Wrong background after Wayland keyboard events {alpha}")
    if triangle:
        errors = [abs(a-b) for a, b in zip(frames[0], expected[3])]
        check(max(errors) <= 2, f"Triangle channel error {max(errors)} exceeds two levels")
        print(f"PASS Linux shaded triangle, maximum channel error {max(errors)} of 255")
    else:
        for i in range(3):
            changed = sum(a != b for a, b in zip(frames[i], expected[i]))
            check(not changed, f"Moving bar frame {i+1} differs in {changed} bytes")
        check(len(set(frames)) == 7, "Expected seven distinct moving bars")
        print("PASS three moving bar frames match ARM64 Mesa pixel for pixel")


def releases(log, count):
    counts = re.findall(rb"Wayland GPU buffers (\d+) submitted, (\d+) released, (\d+) callbacks, "
                        rb"(\d+) peak in flight", log)
    check(len(counts) == 1, "Missing GPU buffer lifetime counters")
    sent, released, callbacks, peak = map(int, counts[0])
    check(sent == released == callbacks, "GPU buffer leaked or reused too early")
    if count > 7:
        check(count <= sent <= count+2 and peak == 2, "Expected two outstanding buffers with bounded shutdown")
    else:
        check(sent == count and peak == 1, "Expected one outstanding buffer per keyboard step")


def check_bar(frame, w, h, i):
    for y in (0, h//2, h-1):
        row = frame[4*w*y:4*w*(y+1)]
        xs = [x for x in range(w) if row[4*x] >= 128]
        check(xs and xs == list(range(xs[0], xs[-1]+1)), "Missing or split moving bar")
        check(abs(xs[0] - (i+1)*0.005*w) <= 2 and abs(xs[-1]+1 - (i+11)*0.005*w) <= 2,
              f"Wrong bar position at frame {i+1}, row {y}")
        check(row[-4:] == bytes((0, 0, 0, 128)), "Changed background during presentation")


def queue_frames(data, expected, metal):
    sizes = [(WIDTH, HEIGHT)]*3
    if metal:
        sizes.extend([(128, 96), (511, 287), (96, 160)])
    pos = 0
    for i in range(60):
        w, h = sizes[i % len(sizes)]
        check(struct.unpack_from("<IIII", data, pos) == (w, h, 0, 1), f"Wrong destination for frame {i}")
        pos += 16
        frame = data[pos:pos+w*h*4]
        check(len(frame) == w*h*4, "Short Metal destination capture")
        pos += len(frame)
        if i < 3:
            check(frame == expected[i], "Queue changed the first three bars")
        check_bar(frame, w, h, i)
    check(pos == len(data), "Unexpected data after queue drain")
    print(f"PASS 60 Weston frames on {len(set(sizes))} destination sizes, two buffers in flight")


def resized_frames(data):
    sizes = [(WIDTH, HEIGHT), (128, 96), (511, 287), (96, 160), (WIDTH, HEIGHT)]
    pos, index = 0, 0
    frames = []
    for i in range(24):
        w, h, fmt, scale = struct.unpack_from("<IIII", data, pos)
        if (w, h) != sizes[index]:
            index += 1
            check(index < len(sizes) and (w, h) == sizes[index] and abs(i - 5*index) <= 1,
                  f"Unexpected negotiated size {w}x{h} on frame {i+1}")
        check(fmt == 0 and scale == 1, "Format changed on resize")
        pos += 16
        pixels = data[pos:pos+w*h*4]
        check(len(pixels) == w*h*4 and pixels[:4] == bytes((0, 0, 0, 128)), "Invalid resized frame")
        pos += len(pixels)
        check_bar(pixels, w, h, i)
        frames.append(((w, h), pixels))
    check(index == len(sizes)-1 and pos == len(data), "Incomplete resize sequence")
    return frames


def compare_resized(data, expected, log):
    check(b"rendered at 5 negotiated sizes" in log, "Client did not resize its EGL surfaces")
    frames = resized_frames(data)
    compared = 0
    for i, ((size, actual), (old_size, reference)) in enumerate(zip(frames, expected)):
        if size == old_size:
            check(actual == reference, f"Resized pixels differ at frame {i+1}")
            compared += 1
    check(compared >= 20, "Resize events moved too far from the reference timing")
    print(f"PASS five negotiated Linux framebuffer sizes, {compared} matching frames")


def native(reference_path, command, metal):
    data = reference_path.read_bytes()
    expected = split(data[:4*SIZE], 4)
    resized = resized_frames(data[4*SIZE:])
    for flag in ("--check", "--triangle-check", "--direct-check", "--direct-triangle-check",
                 "--queue-check", "--resize-check"):
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run([*command, flag], cwd=tmp, capture_output=True,
                                  timeout=60, stdin=subprocess.DEVNULL)
            sys.stderr.buffer.write(proc.stderr)
            if metal and proc.returncode == 77:
                check(b"PASS loaded ANGLE" in proc.stderr and b"no Metal device" in proc.stderr and
                      not proc.stdout, "Invalid Metal device skip")
                print("SKIP Wayland EGL pixel comparison, no Metal device")
                return
            check(not proc.returncode, f"Weston EGL failed with status {proc.returncode}")
            check(b"EGL_EXT_platform_wayland display and window via eglGetProcAddress" in proc.stderr,
                  "Wayland EGL extension entrypoints were bypassed")
            if metal:
                check(b"ANGLE Metal Renderer" in proc.stderr and b"PASS Weston ARM64 EGL" in proc.stderr,
                      "Missing verified ANGLE Metal renderer")
            check(b"unable to load default theme" not in proc.stderr, "Cursor theme unavailable")
            check(not list(Path(tmp).iterdir()), "Leftover files")
            if flag == "--resize-check":
                releases(proc.stderr, 24)
                compare_resized(proc.stdout, resized, proc.stderr)
            elif flag == "--queue-check":
                releases(proc.stderr, 60)
                queue_frames(proc.stdout, expected, metal)
            else:
                if "direct" in flag:
                    releases(proc.stderr, 7)
                compare(proc.stdout, expected, "triangle" in flag)
    print("PASS Wayland shared memory and direct buffers with F11, F11 and Escape")


def resolve(args):
    return [str(Path(arg).resolve()) if Path(arg).exists() else arg for arg in args]


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "linux":
        linux(Path(sys.argv[2]).resolve(), Path(sys.argv[3]), resolve(sys.argv[4:]))
    elif len(sys.argv) >= 4 and sys.argv[1] in ("native", "hosted"):
        native(Path(sys.argv[2]), resolve(sys.argv[3:]), sys.argv[1] == "native")
    else:
        raise SystemExit("Expected linux server destination [runner ...] or native|hosted reference command ...")
