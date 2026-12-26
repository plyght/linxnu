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
                with self.lock:
                    packet = struct.pack("<i", process.pid)
                    n = socket.send_fds(self.control, [packet], [service.fileno()])
                    service.close()
                    if n != len(packet) or self.control.recv(1) != b"D":
                        raise RuntimeError("Linux session bus rejected the connection")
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
