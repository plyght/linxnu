import concurrent.futures
import contextlib
import os
import re
import select
import socket
import struct
import subprocess
import threading
import time

from session import client_env, launch


CONFIG = b"""<busconfig>
  <type>session</type>
  <listen>unix:path=/tmp/linxnu-bus</listen>
  <auth>EXTERNAL</auth>
  <limit name="max_completed_connections">32</limit>
  <limit name="max_incomplete_connections">16</limit>
  <limit name="max_message_size">1048576</limit>
  <limit name="max_message_unix_fds">0</limit>
  <policy context="default">
    <allow user="root"/>
    <allow send_destination="*"/>
    <allow receive_sender="*"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


def address(stream):
    until = time.monotonic() + 20
    data = bytearray()
    while b"\n" not in data and len(data) < 128:
        if not select.select([stream], [], [], max(0, until - time.monotonic()))[0]:
            raise TimeoutError("No session bus address")
        chunk = os.read(stream.fileno(), 128 - len(data))
        if not chunk:
            break
        data.extend(chunk)
    if not re.fullmatch(rb"unix:path=/tmp/linxnu-bus,guid=[a-f0-9]{32}\n", data):
        raise ValueError("Invalid private session bus address")


class SessionBus:
    def __init__(self, control, daemon):
        self.control = control
        self.daemon = daemon
        self.lock = threading.Lock()

    def accept(self, pid, fd):
        with self.lock:
            if self.daemon.poll() is not None:
                raise RuntimeError("The Linux session bus stopped")
            packet = struct.pack("<i", pid)
            n = socket.send_fds(self.control, [packet], [fd])
            if n != len(packet) or self.control.recv(1) != b"D":
                raise RuntimeError("Linux session bus rejected the connection")

    def receive(self, channel, leader, desktop=None, members=None, process=None):
        try:
            packet, files, flags, _ = socket.recv_fds(channel, 8, 2)
        except ConnectionResetError:
            if process is None:
                raise
            process.wait(timeout=2)
            return False
        try:
            if len(packet) != 8 or len(files) != 1 or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
                raise ValueError("Invalid command bus request")
            pid, service = struct.unpack("<ii", packet)
            try:
                if pid <= 0:
                    raise ValueError("Invalid command process")
                session = os.getsid(pid)
                if session != leader and (not members or session not in members or
                                           select.select([members[session]], [], [], 0)[0] or
                                           os.getsid(session) != session):
                    raise ValueError("Incorrect session for command bus request")
            except ProcessLookupError:
                return True
            with socket.socket(fileno=files[0]) as peer:
                files.clear()
                peer.set_inheritable(False)
                if (peer.family != socket.AF_UNIX or peer.type != socket.SOCK_STREAM or
                        peer.getsockname() or peer.getpeername()):
                    raise ValueError("Expected an anonymous command bus socket")
                if service == 1:
                    self.accept(pid, peer.fileno())
                elif service == 8 and desktop is not None and members is not None:
                    if pid == session or pid in members or len(members) >= 16:
                        raise ValueError("Invalid nested terminal session")
                    members[pid] = peer.dup()
                    peer.sendall(b"T")
                elif service in (2, 4) and desktop is not None:
                    with contextlib.ExitStack() as stack:
                        if service == 2:
                            connections = [(b"I", stack.enter_context(desktop.connection()))]
                        else:
                            connections = [(tag, stack.enter_context(item))
                                           for tag, item in zip((b"W", b"A"), desktop.wayland(), strict=True)]
                        try:
                            peer.settimeout(12)
                            for tag, link in connections:
                                if socket.send_fds(peer, [tag], [link.fileno()]) != 1:
                                    raise OSError("Short desktop connection")
                            if peer.recv(1) not in (b"R", b""):
                                raise ValueError("Invalid desktop connection receipt")
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                else:
                    raise ValueError("Unsupported desktop command connection")
        finally:
            for fd in files:
                os.close(fd)
        return True

    def forward(self, channel, process, done, desktop):
        members = {}
        try:
            while not done.is_set():
                ready = select.select([channel, *members.values()], [], [], 0.1)[0]
                for pid, link in list(members.items()):
                    if link in ready:
                        members.pop(pid).close()
                if channel in ready and not self.receive(channel, process.pid, desktop, members, process):
                    break
        finally:
            for link in members.values():
                link.close()

    @contextlib.contextmanager
    def commands(self, command, *, pass_fds, desktop=None, **options):
        host, remote = socket.socketpair(type=socket.SOCK_DGRAM)
        with host, remote, concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            fd = remote.fileno()
            mode = "--desktop-requests" if desktop is not None else "--bus-requests"
            args = [*command, mode, str(fd), str(self.daemon.pid)]
            with launch(args, pass_fds=(*pass_fds, fd), **options) as process:
                remote.close()
                done = threading.Event()
                relay = pool.submit(self.forward, host, process, done, desktop)
                try:
                    yield process
                finally:
                    done.set()
                    relay.result(timeout=17)

    @contextlib.contextmanager
    def client(self, command, arguments, *, pass_fds=(), **options):
        if self.daemon.poll() is not None:
            raise RuntimeError("The Linux session bus stopped")
        service, client = socket.socketpair()
        with service, client:
            fd = client.fileno()
            args = [*command, "--bus-fd", str(fd), str(self.daemon.pid), *arguments]
            options.setdefault("env", client_env())
            with launch(args, pass_fds=(*pass_fds, fd), **options) as process:
                client.close()
                self.accept(process.pid, service.fileno())
                service.close()
                yield process


@contextlib.contextmanager
def session_bus(command, cwd, errors):
    control, service = socket.socketpair()
    with control, service:
        control.settimeout(15)
        args = [*command, "--bus-control", str(service.fileno()), "--ram-file", "session.conf", "--",
                "--nofork", "--config-file=session.conf", "--print-address=1"]
        with launch(args, cwd=cwd, pass_fds=[service.fileno()], env=client_env(),
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors) as daemon:
            service.close()
            with daemon.stdin:
                daemon.stdin.write(CONFIG)
            address(daemon.stdout)
            try:
                yield SessionBus(control, daemon)
            finally:
                control.close()
                if daemon.wait(timeout=15) != 0:
                    raise RuntimeError(f"Linux session bus exited with status {daemon.returncode}")
