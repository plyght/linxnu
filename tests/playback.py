import socket
import struct
import subprocess
import sys

binary = sys.argv[1]
drain = struct.pack("<I", 0)
drop = struct.pack("<I", 0xffffffff)


def pcm(frames):
    return struct.pack("<I", frames) + bytes(4 * frames)


def expect(channel, reply):
    for expected in reply:
        actual = channel.recv(1)
        if actual != bytes([expected]):
            raise AssertionError((reply, actual))


def playback(chunks, replies, rendered=None, *, send_eof=True):
    channel, child = socket.socketpair()
    with channel, child:
        channel.settimeout(10)
        child.setblocking(False)
        fd = child.fileno()
        with subprocess.Popen([binary, str(fd), "--offline"], pass_fds=(fd,),
                              stdout=subprocess.PIPE) as sink:
            child.close()
            try:
                expect(channel, b"R")
                for chunk in chunks:
                    channel.sendall(chunk)
                if send_eof:
                    channel.shutdown(socket.SHUT_WR)
                expect(channel, replies)
                if channel.recv(1):
                    raise AssertionError("Unexpected playback response")
                result, _ = sink.communicate(timeout=10)
                if rendered is None:
                    if sink.returncode != 1:
                        raise AssertionError(("Invalid message accepted", sink.returncode))
                elif sink.returncode or result != f"Rendered {rendered} silent frames\n".encode():
                    raise AssertionError((sink.returncode, result))
            finally:
                if sink.poll() is None:
                    sink.kill()


first = pcm(1)
sizes = [4096, 13, 9, 2048]
batch = b"".join(map(pcm, sizes))
playback([drain, first[:1], first[1:5], first[5:], batch, drain,
          pcm(37), drop, pcm(123), drain, pcm(97)],
         b"DWWWWWDWXWDW", 1 + sum(sizes) + 123)
playback([struct.pack("<I", 4097)], b"", send_eof=False)
playback([first[:3]], b"")
playback([first[:-1]], b"")
playback([first, first[:-1]], b"W", send_eof=False)
left, right = socket.socketpair(type=socket.SOCK_DGRAM)
with left, right:
    fd = right.fileno()
    bad = subprocess.run([binary, str(fd), "--offline"], pass_fds=(fd,), timeout=10)
    if bad.returncode != 64:
        raise AssertionError("Playback accepted a datagram socket")
print("Offline PCM playback passed")
