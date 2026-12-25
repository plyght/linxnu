import array
import hashlib
import os
import socket
import struct
import subprocess
import sys
import tempfile
from pathlib import Path


GLOBALS = [(1, "wl_compositor", 4), (2, "wl_shm", 1), (3, "xdg_wm_base", 1), (4, "wl_output", 3)]


def check(ok, why):
    if not ok:
        raise ValueError(why)


def words(*args):
    return struct.pack(f"<{len(args)}I", *args)


def string(text):
    data = text.encode()+b"\0"
    return words(len(data))+data+b"\0"*(-len(data) % 4)


def message(oid, op, *args):
    data = b"".join(arg if isinstance(arg, bytes) else words(arg) for arg in args)
    return words(oid, ((len(data)+8)<<16) | op)+data


class Session:
    def __init__(self, program, *arguments):
        self.arguments = arguments
        self.program = program
        self.fds = []
        self.output = bytearray()
        self.bad = False

    def __enter__(self):
        self.pipe, fd = socket.socketpair()
        self.pipe.settimeout(5)
        with fd:
            self.proc = subprocess.Popen([self.program, *self.arguments], stdin=fd, stdout=subprocess.PIPE)
        return self

    def __exit__(self, error, *unused):
        try:
            if error:
                return
            try:
                self.pipe.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            if self.bad:
                head = self.read(8)
                obj, size = struct.unpack("<II", head)
                check(obj == 1 and size & 0xffff == 0 and 24 <= size>>16 <= 256,
                      f"Expected wl_display.error, got {head.hex()}")
                self.read((size>>16)-8)
            try:
                check(not self.pipe.recv(1), "Unconsumed Wayland events")
            except ConnectionResetError:
                if not self.bad:
                    raise
            output = self.proc.communicate(timeout=5)[0]
            check(self.proc.returncode == int(self.bad), f"Server exit {self.proc.returncode}")
            check(output == self.output, f"Wrong pixels, received {len(output)} bytes")
        finally:
            self.pipe.close()
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait()
            self.proc.stdout.close()
            for fd in self.fds:
                os.close(fd)

    def memory(self, data):
        fd = os.memfd_create("linxnu-wayland")
        self.fds.append(fd)
        check(os.write(fd, data) == len(data), "Short memory write")
        return fd

    def read(self, size):
        data = b""
        while len(data) < size:
            block = self.pipe.recv(size-len(data))
            check(block, "Unexpected EOF")
            data += block
        return data

    def send(self, data, *fds):
        if not fds:
            self.pipe.sendall(data)
        else:
            controls = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))]
            check(self.pipe.sendmsg([data], controls) == len(data), "Short sendmsg")

    def reject(self, data, *fds):
        self.bad = True
        self.send(data, *fds)

    def expect(self, data):
        actual = self.read(len(data))
        check(actual == data, f"Expected {data.hex()}, got {actual.hex()}")

    def register(self):
        self.send(message(1, 1, 2))
        for name, interface, version in GLOBALS:
            self.expect(message(2, 0, name, string(interface), version))

    def setup(self, acknowledge=True):
        self.register()
        self.send(b"".join(message(2, 0, name, string(interface), version, name+2)
                           for name, interface, version in GLOBALS[:3]))
        self.expect(message(4, 0, 0)+message(4, 0, 1))
        self.send(message(3, 0, 6)+message(5, 2, 7, 6)+message(7, 1, 8)+message(6, 6))
        self.expect(message(8, 0, 0, 0, 0)+message(7, 0, 1))
        if acknowledge:
            self.send(message(7, 4, 1))


def lifecycle(program):
    with Session(program) as s:
        s.setup()
        data = words(99, 1, 2, 3, 88, 4, 5, 6, 77)
        fd = s.memory(data)
        pool = message(4, 0, 9, 8)
        s.send(pool[:1])
        s.send(pool[1:6], fd)
        s.send(pool[6:]+message(9, 2, len(data))+message(9, 0, 10, 4, 3, 2, 16, 1)+message(9, 1))
        s.expect(message(1, 1, 9))
        attach = message(6, 1, 10, 0, 0)+message(6, 9, 0, 0, 3, 2)
        s.send(attach+message(6, 3, 11)+message(6, 3, 12)+message(6, 6))
        s.expect(message(10, 0)+message(11, 0, 16)+message(1, 1, 11)+message(12, 0, 16)+message(1, 1, 12))
        s.output += words(3, 2, 1, 1, 1, 2, 3, 4, 5, 6)
        os.pwrite(fd, words(7), 4)
        s.send(attach+message(10, 0))
        s.expect(message(1, 1, 10))
        s.send(message(3, 1, 10)+message(6, 6)+message(10, 0))
        s.expect(message(1, 1, 10))
        s.output += words(3, 2, 1, 1, 7, 2, 3, 4, 5, 6)
        s.send(message(6, 1, 0, 0, 0)+message(6, 6)+message(6, 6))
        s.expect(message(8, 0, 0, 0, 0)+message(7, 0, 2))
        s.send(message(7, 4, 2)+message(8, 0)+message(7, 0)+message(6, 0)+message(5, 0))
        for oid in (8, 7, 6, 5):
            s.expect(message(1, 1, oid))

    with Session(program) as s:
        s.setup()
        fds = [s.memory(words(i, i, i, i)) for i in (1, 2)]
        s.send(message(4, 0, 9, 16)+message(4, 0, 10, 16), *fds)
        for pool in (9, 10):
            s.send(message(pool, 0, pool+2, 0, 2, 2, 8, 0)+message(6, 1, pool+2, 0, 0))
        s.send(message(6, 8, 2)+message(6, 6))
        s.expect(message(12, 0))
        s.output += words(2, 2, 0, 2, 2, 2, 2, 2)


def rejection(program):
    for data in (words(0, 8<<16), words(1, 7<<16), words(1, 9<<16), words(1, 4100<<16),
                 words(1, 12<<16), b"x", message(1, 1, 1), message(1, 0, 512)):
        with Session(program) as s:
            s.reject(data)
    for data in (message(2, 0, 1, string("wl_shm"), 1, 3), message(2, 0, 2, string("wl_shm"), 2, 3),
                 message(2, 0, 1, 4, b"abcd", 1, 3), message(2, 0, 1, 0xffffffff, 1, 1, 3)):
        with Session(program) as s:
            s.register()
            s.reject(data)
    for data in (message(7, 4, 2), message(6, 0), message(5, 0), message(7, 0), message(3, 0, 9),
                 message(6, 1, 3, 0, 0), message(6, 8, 0), message(4, 0, 9, 64)):
        with Session(program) as s:
            s.setup()
            s.reject(data)
    with Session(program) as s:
        s.setup(False)
        s.send(message(4, 0, 9, 4)+message(9, 0, 10, 0, 1, 1, 4, 1), s.memory(words(0)))
        s.reject(message(6, 1, 10, 0, 0))
    for args in [(0, 0, 1, 4, 1), (4, 2, 2, 8, 0), (0, 3, 1, 8, 1), (0, 1, 0xffffffff, 4, 0),
                 (0xfffffffc, 1, 1, 4, 0), (0, 1, 1, 0xfffffffc, 0), (0, 1, 1, 4, 2)]:
        with Session(program) as s:
            s.setup()
            s.send(message(4, 0, 9, 16), s.memory(bytes(16)))
            s.reject(message(9, 0, 10, *args))
    with Session(program) as s:
        s.setup()
        fd = s.memory(bytes(16))
        s.send(message(4, 0, 9, 16)+message(9, 0, 10, 0, 2, 2, 8, 1)+message(9, 1), fd)
        s.expect(message(1, 1, 9))
        os.ftruncate(fd, 0)
        s.reject(message(6, 1, 10, 0, 0)+message(6, 6))
    with tempfile.NamedTemporaryFile() as named, tempfile.TemporaryFile() as unlinked:
        for file in (named, unlinked):
            file.truncate(16)
            with Session(program) as s:
                s.setup()
                s.reject(message(4, 0, 9, 16), file.fileno())
    with Session(program) as s:
        s.setup()
        s.reject(message(4, 0, 9, 16), s.pipe.fileno())
    with Session(program) as s:
        s.setup()
        s.reject(message(4, 0, 9, 16), *([s.memory(bytes(16))]*32))


def hashes(output):
    size = 16+250*250*4
    check(len(output) == 3*size, "Expected three full frames")
    result = []
    for pos in range(0, len(output), size):
        check(output[pos:pos+16] == words(250, 250, 1, 1), "Unexpected Weston buffer metadata")
        result.append(hashlib.sha256(output[pos+16:pos+size]).hexdigest())
    check(len(set(result)) == 3, "Callback timestamps did not advance animation")
    return "".join(x+"\n" for x in result)


def linux(program, reference):
    root = Path("build/wayland").resolve()
    command = ["qemu-aarch64", "-U", "LD_LIBRARY_PATH", "-L", str(root), str(root/"usr/bin/weston-simple-shm")]
    host, guest = socket.socketpair()
    with tempfile.TemporaryDirectory() as tmp, host, guest:
        env = dict(os.environ, WAYLAND_SOCKET=str(guest.fileno()), HOME=tmp, XDG_RUNTIME_DIR=tmp)
        with subprocess.Popen([program.resolve()], stdin=host, stdout=subprocess.PIPE, cwd=tmp) as server, \
                subprocess.Popen(command, cwd=tmp, pass_fds=(guest.fileno(),), env=env) as client:
            try:
                host.close()
                guest.close()
                frames = server.communicate(timeout=20)[0]
                check(client.wait(timeout=5) == 0 and server.returncode == 0, "Wayland session failed")
                check(not list(Path(tmp).iterdir()), "Leftover Wayland files")
                reference.write_text(hashes(frames))
            finally:
                for proc in (client, server):
                    if proc.poll() is None:
                        proc.kill()
    print("PASS Alpine ARM64 weston-simple-shm, xdg-shell, wl_shm and three animated frames")


def standalone_case(program, command, fault):
    host, guest = socket.socketpair()
    broker, control = socket.socketpair()
    with host, guest, broker, control, os.fdopen(os.memfd_create("frames"), "w+b") as frames:
        broker.settimeout(30)
        with subprocess.Popen([program], stdin=host, stdout=frames) as server, \
                subprocess.Popen(command, stdin=guest, stdout=control, stderr=subprocess.PIPE) as client:
            try:
                host.close()
                guest.close()
                control.close()
                size = broker.recv(4, socket.MSG_WAITALL)
                check(size == words(250*250*4), "Wrong Weston pool size")
                with os.fdopen(os.memfd_create("weston"), "w+b") as pool:
                    pool.truncate(250*250*4 + (fault == "size"))
                    fds = [pool.fileno()]
                    if fault == "duplicate":
                        fds *= 2
                    if fault == "socket":
                        fds = [broker.fileno()]
                    rights = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))]
                    if fault == "missing":
                        rights = []
                    reply = b"X" if fault == "tag" else b"P"
                    check(broker.sendmsg([reply], rights) == 1, "Short Weston pool reply")
                log = client.communicate(timeout=30)[1]
                check(server.wait(timeout=10) == 0, "Wayland server failed")
                frames.seek(0)
                data = frames.read()
                if fault:
                    check(client.returncode == 70 and not data and b"rejected pool transfer" in log,
                          f"Invalid pool accepted or client crashed on {fault}")
                else:
                    check(client.returncode == 0 and b"simple-shm exiting" in log, "Weston client failed")
                    check(not broker.recv(1), "Unexpected pool requests")
                return data
            finally:
                for process in (client, server):
                    if process.poll() is None:
                        process.kill()


def standalone(program, reference, command):
    data = standalone_case(program, command, None)
    check(hashes(data) == reference.read_text(), "Standalone Weston pixels differ from Linux")
    for fault in ("size", "missing", "duplicate", "socket", "tag"):
        standalone_case(program, command, fault)
    print("PASS isolated Weston frames match Linux and malformed pool transfers are rejected")


def native(reference, command):
    command = [str(Path(arg).resolve()) if Path(arg).exists() else arg for arg in command]
    with tempfile.TemporaryDirectory() as tmp:
        proc = subprocess.run(command, cwd=tmp, stdout=subprocess.PIPE, timeout=60, stdin=subprocess.DEVNULL)
        check(not proc.returncode and not list(Path(tmp).iterdir()), "Native Wayland session failed")
        check(hashes(proc.stdout) == reference.read_text(), "Native Wayland pixels differ from Linux")
    print("PASS all three Weston frames match the original ARM64 Linux program byte for byte")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "wire":
        lifecycle(sys.argv[2])
        rejection(sys.argv[2])
        print("PASS Wayland lifecycle, descriptor transfer, bounds and rejection tests")
    elif len(sys.argv) == 4 and sys.argv[1] == "linux":
        linux(Path(sys.argv[2]), Path(sys.argv[3]))
    elif len(sys.argv) >= 5 and sys.argv[1] == "standalone":
        standalone(sys.argv[2], Path(sys.argv[3]), sys.argv[4:])
    elif len(sys.argv) >= 4 and sys.argv[1] == "native":
        native(Path(sys.argv[2]), sys.argv[3:])
    else:
        raise SystemExit("Expected wire server, linux server reference, standalone server reference command or native reference command")
