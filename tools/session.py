import contextlib
import json
import os
import socket
import subprocess
import tempfile


def endpoints(channel, tag, count):
    data, fds, flags, _ = socket.recv_fds(channel, 1, count + 1)
    if data != tag or len(fds) != count or flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC):
        for fd in fds:
            os.close(fd)
        raise ValueError(f"Missing private {tag!r} connection")
    result = []
    try:
        for fd in fds:
            item = socket.socket(fileno=fd)
            result.append(item)
            item.set_inheritable(False)
    except BaseException:
        for item in result:
            item.close()
        for fd in fds[len(result):]:
            os.close(fd)
        raise
    return result


@contextlib.contextmanager
def launch(command, **options):
    with subprocess.Popen(command, **options) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


class Desktop:
    def __init__(self, channel, cwd, errors):
        self.channel = channel
        self.cwd = cwd
        self.errors = errors
        self.channel.settimeout(45)
        self.ipc, self.seat = endpoints(channel, b"I", 2)
        self.seat.settimeout(5)

    def close(self):
        self.ipc.close()
        self.seat.close()

    def request(self, message):
        self.channel.sendall(b"I")
        ipc, seat = endpoints(self.channel, b"I", 2)
        with ipc, seat:
            ipc.settimeout(10)
            ipc.sendall(json.dumps(message).encode() + b"\n")
            with ipc.makefile("rb") as stream:
                data = stream.readline(65537)
            if len(data) > 65536 or not data.endswith(b"\n"):
                raise ValueError("Invalid Niri response")
            reply = json.loads(data)
            if list(reply) != ["Ok"]:
                raise ValueError(f"Niri rejected {message!r}")
            return reply["Ok"]

    @contextlib.contextmanager
    def application(self, command, shell=False):
        self.channel.sendall(b"W")
        display, allocator = endpoints(self.channel, b"W", 2)
        with display, allocator, contextlib.ExitStack() as stack:
            args = list(command)
            extra = ()
            if shell:
                parent, child = socket.socketpair()
                stack.enter_context(parent)
                stack.enter_context(child)
                parent.settimeout(45)
                extra = (child.fileno(),)
                args.extend(["--ipc-fd", str(child.fileno()), "--no-color"])
            process = stack.enter_context(launch(args, pass_fds=extra, cwd=self.cwd,
                                                 stdin=display, stdout=allocator, stderr=self.errors))
            display.close()
            allocator.close()
            if shell:
                child.close()
                ipc, = endpoints(parent, b"Q", 1)
                stack.enter_context(ipc)
                parent.close()
            yield process
            if shell and process.poll() is None:
                ipc.sendall(b"\x01")
            if process.wait(timeout=15):
                raise RuntimeError(f"{command[-1]} failed with status {process.returncode}")


@contextlib.contextmanager
def desktop(command, cwd, config, output, errors, image=None):
    if (config is None) == (image is None):
        raise ValueError("Expected one Niri configuration source")
    host, guest = socket.socketpair()
    with host, guest, contextlib.ExitStack() as stack:
        args = [*command, "--session-fd", str(guest.fileno())]
        fds = [guest.fileno()]
        env = None
        if image is None:
            source = stack.enter_context(tempfile.TemporaryFile())
            source.write(config)
            source.seek(0)
            args.extend(["--ram-file", "config.kdl", "--"])
        else:
            source = subprocess.DEVNULL
            fds.append(image.fileno())
            env = dict(os.environ, LINXNU_SAMPLE_FD=str(image.fileno()))
            env.pop("LINXNU_SAMPLE_GPT", None)
        args.extend(["--config", "config.kdl"])
        with launch(args, pass_fds=fds, cwd=cwd, env=env, stdin=source, stdout=output, stderr=errors) as niri:
            guest.close()
            with contextlib.closing(Desktop(host, cwd, errors)) as session:
                yield session, niri
            if niri.poll() is None:
                host.sendall(b"Q")
            if niri.wait(timeout=30):
                raise RuntimeError(f"Niri exited with status {niri.returncode}")
