import hashlib
import mmap
import os
import selectors
import struct
import subprocess
import sys
import tempfile
from pathlib import Path


WIDTH, HEIGHT, STRIDE = 769, 433, 3136
ROW = WIDTH*4
EVENT = struct.Struct("<qqHHi")
SYNC = EVENT.pack(0, 0, 0, 0, 0)


def key(code):
    return EVENT.pack(0, 0, 1, code, 1)+EVENT.pack(0, 0, 1, code, 0)+SYNC


def tip(x, y, pressed):
    return (EVENT.pack(0, 0, 3, 0, x)+EVENT.pack(0, 0, 3, 1, y) +
            EVENT.pack(0, 0, 1, 272, pressed)+SYNC)


ACTIONS = [
    b"",
    tip(42, 71, 1), tip(202, 191, 1), tip(341, 191, 0),
    key(5), key(13), tip(120, 70, 1), tip(120, 220, 0),
    key(44), key(46), key(3), key(12),
    tip(0, 0, 1), tip(WIDTH-1, HEIGHT-1, 0), key(44),
    tip(WIDTH//2-36, HEIGHT-44, 1), tip(WIDTH//2-36, HEIGHT-44, 0),
    tip(WIDTH-1, 0, 1), tip(WIDTH-1, HEIGHT-1, 0), key(46),
]


def check(frames):
    def pixel(index, x, y):
        return struct.unpack_from("<I", frames[index], y*ROW + x*4)[0]

    if (len(frames) != len(ACTIONS) or pixel(0, 42, 71) != 0xfff8f8f5 or
            pixel(1, 42, 71) != 0xff3167e8 or pixel(2, 122, 131) != 0xff3167e8 or
            pixel(3, 300, 191) != 0xff3167e8 or pixel(7, 120, 138) != 0xffee5b45 or
            pixel(7, 127, 138) != 0xffee5b45 or frames[8] != frames[5] or
            frames[11] != frames[0] or pixel(12, 0, 0) != 0xff3167e8 or
            pixel(13, WIDTH-1, HEIGHT-1) != 0xff3167e8 or frames[14] != frames[0] or
            pixel(18, WIDTH-1, 89) != 0xff019879 or frames[19] != frames[16]):
        raise SystemExit("Unexpected draw, color, brush, undo or clear result")
    return "".join(hashlib.sha256(frame).hexdigest()+"\n" for frame in frames)


def linux(binary, output):
    frames = []
    memory = os.memfd_create("linxnu-canvas")
    ready = os.eventfd(0)
    os.ftruncate(memory, STRIDE*HEIGHT)
    command = ["qemu-aarch64", str(binary.resolve()), str(WIDTH), str(HEIGHT), str(STRIDE), str(memory)]
    try:
        with tempfile.TemporaryDirectory() as directory, mmap.mmap(memory, STRIDE*HEIGHT) as pixels:
            pixels[:] = b"\xa5" * len(pixels)
            with subprocess.Popen(command, cwd=directory, pass_fds=(memory,),
                                  stdin=subprocess.PIPE, stdout=ready) as client:
                try:
                    with selectors.DefaultSelector() as events:
                        events.register(ready, selectors.EVENT_READ)
                        for i, action in enumerate(ACTIONS):
                            client.stdin.write(action)
                            client.stdin.flush()
                            if not events.select(10) or os.eventfd_read(ready) != 1:
                                raise SystemExit(f"Missing Linux frame {i}, exit status {client.poll()}")
                            for offset in range(0, len(pixels), STRIDE):
                                if pixels[offset+ROW:offset+STRIDE] != b"\xa5" * (STRIDE-ROW):
                                    raise SystemExit("Renderer overwrote stride padding")
                            frames.append(b"".join(pixels[offset:offset+ROW]
                                                   for offset in range(0, len(pixels), STRIDE)))
                    client.stdin.close()
                    if client.wait(timeout=10) or list(Path(directory).iterdir()):
                        raise SystemExit("Linux client failed to clean up")
                finally:
                    if client.poll() is None:
                        client.kill()
    finally:
        os.close(ready)
        os.close(memory)
    output.write_text(check(frames))
    print(f"PASS {len(frames)} ARM64 Linux frames, evdev input, memfd, eventfd, stride bounds and undo")


def native(reference, args):
    command = [str(Path(arg).resolve()) if Path(arg).exists() else arg for arg in args]
    with tempfile.TemporaryDirectory() as directory:
        proc = subprocess.run(command, cwd=directory, capture_output=True, timeout=60, input=b"".join(ACTIONS))
        sys.stderr.buffer.write(proc.stderr)
        size = ROW*HEIGHT
        if proc.returncode or len(proc.stdout) != len(ACTIONS)*size or list(Path(directory).iterdir()):
            raise SystemExit(f"Invalid native session, status {proc.returncode}, {len(proc.stdout)} bytes")
    frames = [proc.stdout[i:i+size] for i in range(0, len(proc.stdout), size)]
    if check(frames) != reference.read_text():
        raise SystemExit("Native pixels differ from original ARM64 Linux executable")
    print(f"PASS {len(frames)} native client frames match Linux byte for byte")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "linux":
        linux(Path(sys.argv[2]), Path(sys.argv[3]))
    elif len(sys.argv) >= 4 and sys.argv[1] == "native":
        native(Path(sys.argv[2]), sys.argv[3:])
    else:
        raise SystemExit("Expected linux ELF reference or native reference command ...")
