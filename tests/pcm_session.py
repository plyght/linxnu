import contextlib
import os
import socket
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.append(str(Path(__file__).resolve().parent))
from pcm_output import Playback
from private_bus import session_bus
from session import command_stream, desktop, root_image, session_owner, shared_root
from volumes import digest

APLAY = b"aplay --period-size=256 --buffer-size=1024 -t raw -f S16_LE -r48000 -c2 /home/linxnu/silence.pcm"
FRAMES = 4352


def check_stream(fd):
    with socket.socket(fileno=fd) as peer, peer.makefile("rb") as source:
        peer.settimeout(5)
        peer.sendall(b"R")
        received = 0
        while True:
            count, = struct.unpack("<I", source.read(4))
            if count == 0:
                if received != FRAMES:
                    raise ValueError("Unexpected audio length")
                peer.sendall(b"D")
                break
            if count > 4096 or received + count > FRAMES or source.read(count * 4) != bytes(count * 4):
                raise ValueError("Invalid PCM frame data")
            received += count
            peer.sendall(b"W")
        if source.read(1):
            raise ValueError("Audio continued after drain")
        print(f"Received {received} silent frames")


def exercise(image, cwd, errors, output, compositor, command, daemon, helper):
    if helper == "-":
        player = Playback([sys.executable, "-ISB", Path(__file__).resolve(), "--check-stream"], output=output)
        verb = "Received"
    else:
        player = Playback([Path(helper).resolve()], offline=True, output=output)
        verb = "Rendered"
    with contextlib.closing(player), shared_root(command, image, cwd, errors, user="linxnu") as root, session_bus(
            daemon, cwd, errors, identity=session_owner(root, "linxnu"), playback=player) as bus, desktop(
                compositor, cwd, None, subprocess.DEVNULL, errors, root=root) as (session, _), command_stream(
                    command, root, cwd, errors, bus=bus, compositor=session) as (client, shell):
        client.settimeout(35)
        client.sendall(b"exec /usr/bin/" + APLAY + b"\n")
        client.shutdown(socket.SHUT_WR)
        reply = bytearray()
        while data := client.recv(4096):
            reply.extend(data)
            if len(reply) > 65536:
                raise ValueError("Excess output from aplay")
        if shell.wait(timeout=10):
            raise RuntimeError(f"Installed aplay failed with {reply[:2048]!r}")
    report = os.pread(output.fileno(), 256, 0)
    if player.failures or report != f"{verb} {FRAMES} silent frames\n".encode():
        raise ValueError(f"Playback did not complete cleanly ({player.failures}, {report!r})")
    print("PASS installed aplay and private session,", report.decode().strip())


def run(path, *args):
    commands = [[*args[:-4], Path(binary).resolve()] for binary in args[-4:-1]]
    with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryFile() as errors, tempfile.TemporaryFile() as out:
        with root_image(path) as image:
            before = digest(path)
            try:
                exercise(image, folder, errors, out, *commands, args[-1])
            except Exception:
                sys.stderr.buffer.write(os.pread(errors.fileno(), 4096, 0))
                raise
            if before != digest(path) or os.listdir(folder):
                raise ValueError("Playback changed the Linux test image or host directory")


if __name__ == "__main__":
    if sys.argv[1] == "--check-stream":
        check_stream(int(sys.argv[2]))
    else:
        run(Path(sys.argv[1]), *sys.argv[2:])
