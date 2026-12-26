import contextlib
import fcntl
import json
import os
import signal
import socket
import stat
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
                if options.get("start_new_session"):
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    process.kill()
                process.wait()


@contextlib.contextmanager
def root_image(path):
    before = os.lstat(path)
    if not stat.S_ISREG(before.st_mode) or before.st_size < 1 << 20:
        raise ValueError("Expected a regular Linux image")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as image:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = os.fstat(fd)
        if not os.path.samestat(before, current) or not stat.S_ISREG(current.st_mode):
            raise ValueError("Linux image changed while opening")
        yield image
        after = os.fstat(fd)
        if (not os.path.samestat(after, os.lstat(path)) or current.st_size != after.st_size or
                current.st_mtime_ns != after.st_mtime_ns):
            raise ValueError("Linux image changed during session")


def root_env(image):
    env = dict(os.environ, LINXNU_SAMPLE_FD=str(image.fileno()))
    env.pop("LINXNU_SAMPLE_GPT", None)
    return env


@contextlib.contextmanager
def command_stream(command, image, cwd, errors):
    client, server = socket.socketpair()
    with client, server, launch([*command, "--command-stream"], cwd=cwd, env=root_env(image),
                                pass_fds=[image.fileno()], stdin=server, stdout=server, stderr=errors,
                                start_new_session=True) as shell:
        server.close()
        yield client, shell
        client.close()
        code = shell.wait(timeout=20)
        if code < 0 or code == 125:
            raise RuntimeError(f"Linux command process exited with status {code}")


class Desktop:
    def __init__(self, channel, cwd, errors, image=None):
        self.channel = channel
        self.cwd = cwd
        self.errors = errors
        self.image = image
        self.channel.settimeout(45)
        self.ipc, self.seat = endpoints(channel, b"I", 2)
        self.seat.settimeout(5)

    def close(self):
        self.ipc.close()
        self.seat.close()

    def connection(self):
        self.channel.sendall(b"I")
        ipc, seat = endpoints(self.channel, b"I", 2)
        seat.close()
        return ipc

    def request(self, message):
        with self.connection() as ipc:
            ipc.settimeout(30)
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
    def application(self, command, shell=False, channels=None):
        if channels and (not shell or set(channels) - {"niri", "shell"}):
            raise ValueError("Expected private Quickshell channels")
        self.channel.sendall(b"W")
        display, allocator = endpoints(self.channel, b"W", 2)
        with display, allocator, contextlib.ExitStack() as stack:
            args = list(command)
            extra = ()
            env = None
            if shell:
                parent, child = socket.socketpair()
                stack.enter_context(parent)
                stack.enter_context(child)
                parent.settimeout(45)
                extra = (child.fileno(),)
                args.extend(["--ipc-fd", str(child.fileno())])
                for name, stream in (channels or {}).items():
                    if stream.fileno() < 3 or stream.fileno() in extra:
                        raise ValueError("Invalid or repeated Quickshell stream")
                    extra += (stream.fileno(),)
                    args.extend([f"--{name}-fd", str(stream.fileno())])
                args.append("--no-color")
                if self.image is not None:
                    extra += (self.image.fileno(),)
                    env = root_env(self.image)
            process = stack.enter_context(launch(args, pass_fds=extra, cwd=self.cwd, env=env,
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
def desktop(command, cwd, config, output, errors, image=None, notify=None):
    if (config is None) == (image is None):
        raise ValueError("Expected one Niri configuration source")
    host, guest = socket.socketpair()
    with host, guest, contextlib.ExitStack() as stack:
        args = list(command)
        fds = [guest.fileno()]
        if notify is not None:
            args.extend(["--close-fd", str(notify.fileno())])
            fds.append(notify.fileno())
        args.extend(["--session-fd", str(guest.fileno())])
        env = None
        if image is None:
            source = stack.enter_context(tempfile.TemporaryFile())
            source.write(config)
            source.seek(0)
            args.extend(["--ram-file", "config.kdl", "--"])
        else:
            source = subprocess.DEVNULL
            fds.append(image.fileno())
            env = root_env(image)
        args.extend(["--config", "config.kdl"])
        with launch(args, pass_fds=fds, cwd=cwd, env=env, stdin=source, stdout=output, stderr=errors) as niri:
            guest.close()
            with contextlib.closing(Desktop(host, cwd, errors, image)) as session:
                yield session, niri
            if niri.poll() is None:
                host.sendall(b"Q")
            if niri.wait(timeout=30):
                raise RuntimeError(f"Niri exited with status {niri.returncode}")
