import concurrent.futures
import contextlib
import errno
import os
import re
import select
import socket
import struct
import subprocess
import threading
import time

from name_reply import name_reply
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


def command_mode(*, has_desktop, network=False):
    if not has_desktop:
        return "--bus-requests"
    return "--network-requests" if network is True else "--desktop-requests"


_LOOKUPS = threading.BoundedSemaphore(8)


def resolve_name(peer, query):
    slots = _LOOKUPS
    if not slots.acquire(blocking=False):
        return
    fd = peer.detach()

    def answer():
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM, fileno=fd) as reply:
                data = name_reply(query)
                if data:
                    reply.send(data, socket.MSG_DONTWAIT)
        except OSError:
            pass
        finally:
            slots.release()

    try:
        threading.Thread(target=answer, daemon=True).start()
    except RuntimeError:
        os.close(fd)
        slots.release()


class DisplayListener:
    def __init__(self, peer, pid):
        self.channel = peer.dup()
        self.channel.setblocking(False)
        self.pid = pid
        self.limit = self.credit = 0

    def drain(self):
        while True:
            try:
                data = self.channel.recv(17)
            except BlockingIOError:
                return True
            except OSError:
                return False
            if not data:
                return False
            for value in data:
                if not self.limit and 1 <= value <= 16:
                    self.limit = self.credit = value
                elif value == ord("A") and self.credit < self.limit:
                    self.credit += 1
                else:
                    return False

    def connect(self, peer, pid):
        if not self.credit:
            return False
        if socket.send_fds(self.channel, [b"X"], [peer.fileno()]) != 1:
            return False
        self.credit -= 1
        try:
            self.channel.sendall(struct.pack("<i", pid))
        except OSError:
            self.channel.close()
            return False
        return True


class SessionBus:
    def __init__(self, control, daemon, identity=None, *, network=False, playback=None):
        self.control = control
        self.daemon = daemon
        self.identity = identity
        self.network = network
        self.playback = playback
        self.lock = threading.Lock()
        self.displays = {}
        self.display_lock = threading.Lock()
        self.document_target = None

    @contextlib.contextmanager
    def documents(self, desktop):
        if desktop is None or self.document_target is not None:
            raise ValueError("Expected one active desktop for opening documents")
        client, server = socket.socketpair(type=socket.SOCK_DGRAM)
        with client, server:
            client.setblocking(False)
            self.document_target = desktop, client
            try:
                yield server
            finally:
                self.document_target = None

    def close_displays(self):
        with self.display_lock:
            if self.displays is not None:
                for listener in self.displays.values():
                    listener.drain()
                    listener.channel.close()
                self.displays = None

    def display_listener(self, key):
        listener = self.displays.get(key)
        if listener and not listener.drain():
            self.displays.pop(key).channel.close()
            return None
        return listener

    def display_ready(self, number, pid):
        with self.display_lock:
            if self.displays is None or not 0 <= number <= 15:
                return False
            listener = self.display_listener(number)
            return listener is not None and listener.pid == pid and listener.credit > 0

    def display(self, peer, pid, key, bind):
        peer.setblocking(False)
        try:
            peer.recv(1)
            return
        except BlockingIOError:
            pass
        except OSError:
            return
        with self.display_lock:
            if self.displays is None:
                return
            listener = self.display_listener(key)
            try:
                if bind and listener is None:
                    listener = DisplayListener(peer, pid)
                    try:
                        if peer.send(b"B") == 1:
                            self.displays[key] = listener
                            return
                    finally:
                        if key not in self.displays:
                            listener.channel.close()
                elif not bind and listener and listener.connect(peer, pid):
                    return
            except OSError:
                pass
            with contextlib.suppress(OSError):
                peer.send(b"E")

    def accept(self, pid, fd, identity=None):
        if identity != self.identity:
            raise ValueError("Incorrect Linux owner for the session bus")
        with self.lock:
            if self.daemon.poll() is not None:
                raise RuntimeError("The Linux session bus stopped")
            packet = struct.pack("<i", pid)
            n = socket.send_fds(self.control, [packet], [fd])
            if n != len(packet) or self.control.recv(1) != b"D":
                raise RuntimeError("Linux session bus rejected the connection")

    def receive(self, channel, leader, desktop=None, members=None, process=None):
        try:
            packet, files, flags, _ = socket.recv_fds(channel, 9 + 1232, 2)
        except ConnectionResetError:
            if process is None:
                raise
            process.wait(timeout=2)
            return False
        try:
            if len(packet) < 8 or len(files) != 1 or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
                raise ValueError("Invalid command bus request")
            pid, service = struct.unpack_from("<ii", packet)
            if service == 16:
                if self.network is not True or desktop is None or not 12 <= len(packet) - 8 <= 1232:
                    raise ValueError("Invalid desktop hostname request")
            elif service == 256:
                if (desktop is None or not 1 <= len(packet) - 9 <= 1232 or
                        packet[8:10] not in (b"L/", b"G/")):
                    raise ValueError("Invalid desktop document request")
            elif service in (32, 64):
                if desktop is None or len(packet) != 12:
                    raise ValueError("Invalid desktop display request")
                key, = struct.unpack_from("<i", packet, 8)
                if not 0 <= key < 32:
                    raise ValueError("Invalid desktop display number")
            elif len(packet) != 8 and (len(packet) != 16 or service != 1):
                raise ValueError("Unexpected command identity")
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
                kind = socket.SOCK_DGRAM if service == 16 else socket.SOCK_STREAM
                try:
                    anonymous = (peer.family == socket.AF_UNIX and peer.type == kind and
                                 not peer.getsockname() and not peer.getpeername())
                except OSError as exc:
                    if service in (16, 32, 64, 128, 256) and exc.errno in (
                            errno.EINVAL, errno.ENOTCONN, errno.ECONNRESET, errno.ECONNREFUSED):
                        return True
                    raise
                if not anonymous:
                    raise ValueError("Expected an anonymous command bus socket")
                if service == 16:
                    resolve_name(peer, packet[8:])
                elif service == 128 and desktop is not None:
                    if self.playback is not None:
                        self.playback.accept(peer)
                elif service == 256:
                    target = self.document_target
                    if target is not None and target[0] is desktop:
                        with contextlib.suppress(OSError):
                            socket.send_fds(target[1], [packet[8:]], [peer.fileno()])
                elif service in (32, 64):
                    self.display(peer, pid, key, service == 32)
                elif service == 1:
                    owner = struct.unpack_from("<ii", packet, 8) if len(packet) == 16 else None
                    self.accept(pid, peer.fileno(), owner)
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
            mode = command_mode(has_desktop=desktop is not None, network=self.network)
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
            mode = "--bus-fd" if self.identity is None else "--user-bus-fd"
            args = [*command, mode, str(fd), str(self.daemon.pid), *arguments]
            if self.identity is not None:
                service.sendall(struct.pack("<ii", *self.identity))
            options.setdefault("env", client_env())
            with launch(args, pass_fds=(*pass_fds, fd), **options) as process:
                client.close()
                owner = None
                if self.identity is not None:
                    data = bytearray()
                    until = time.monotonic() + 45
                    while len(data) < 8:
                        if not select.select([service], [], [], max(0, until - time.monotonic()))[0]:
                            raise TimeoutError("Missing Linux bus owner")
                        part = service.recv(8 - len(data))
                        if not part:
                            raise ValueError("Linux bus owner unavailable")
                        data.extend(part)
                    owner = struct.unpack("<ii", data)
                self.accept(process.pid, service.fileno(), owner)
                service.close()
                yield process


@contextlib.contextmanager
def session_bus(command, cwd, errors, *, identity=None, network=False, playback=None):
    owner = []
    config = CONFIG
    if identity is not None:
        if (not isinstance(identity, tuple) or len(identity) != 2 or
                not all(type(item) is int and 0 < item < 1 << 31 for item in identity)):
            raise ValueError("Expected a positive Linux UID and primary GID")
        owner = ["--session-owner", *map(str, identity)]
        config = CONFIG.replace(b'user="root"', b'user="%d"' % identity[0])
    control, service = socket.socketpair()
    with control, service:
        control.settimeout(15)
        args = [*command, "--bus-control", str(service.fileno()), *owner, "--ram-file", "session.conf", "--",
                "--nofork", "--config-file=session.conf", "--print-address=1"]
        with launch(args, cwd=cwd, pass_fds=[service.fileno()], env=client_env(),
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors) as daemon:
            service.close()
            with daemon.stdin:
                daemon.stdin.write(config)
            address(daemon.stdout)
            bus = SessionBus(control, daemon, identity, network=network, playback=playback)
            try:
                yield bus
            finally:
                bus.close_displays()
                control.close()
                if daemon.wait(timeout=15) != 0:
                    raise RuntimeError(f"Linux session bus exited with status {daemon.returncode}")
