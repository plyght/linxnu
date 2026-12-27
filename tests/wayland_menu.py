import os
import re
import select
import shlex
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from desktop_commands import WIDTH, captures, dismiss, locked, require, send_input
from desktop_session import HEIGHT
from applications import fork_connection
from pond_wallpaper import _png
from private_bus import session_bus
from quickshell import LAYER
from session import command_stream, desktop, root_image, session_owner, shared_root
from volumes import digest

MENUS = (("menu", b"/usr/bin/wmenu -p Linux"), ("launcher", b"/usr/bin/fuzzel --dmenu --prompt=Linux"))


def wait_for_menu(session, stream, blank, namespace):
    deadline = time.monotonic() + 45
    layer = dict(LAYER, namespace=namespace, layer="Overlay", keyboard_interactivity="Exclusive")
    for frame in stream:
        ready = frame.count(blank) < WIDTH * (HEIGHT - 8) and len(set(memoryview(frame).cast("I"))) > 16
        if ready and session.request("Layers") == {"Layers": [layer]}:
            return
        require(time.monotonic() < deadline, f"No rendered {namespace} layer")


def screenshot(channel):
    channel.settimeout(45)
    channel.sendall(b"/usr/bin/grim -o winit - 2>/tmp/grim.err\n")
    channel.shutdown(socket.SHUT_WR)
    with channel.makefile("rb") as source:
        data = source.read(1 << 20)
    require(_png(data) and struct.unpack_from(">II", data, 16) == (WIDTH, HEIGHT), "Wrong Grim screenshot")


def local_server(channel, output):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.TemporaryDirectory() as directory:
        cert = Path(directory) / "cert.pem"
        key = Path(directory) / "key.pem"
        settings = Path(directory) / "openssl.cnf"
        settings.write_text("[req]\ndistinguished_name=dn\nx509_extensions=server\n[dn]\n"
                            "[server]\nsubjectAltName=IP:127.0.0.1\n", encoding="ascii")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-config", settings, "-keyout", key, "-out", cert],
                       capture_output=True, check=True, timeout=30)
        context.load_cert_chain(cert, key)
        trust = shlex.quote(cert.read_text(encoding="ascii"))
    channel.sendall(f"printf '%s' {trust} >/tmp/loopback.pem && echo ready\n".encode("ascii"))
    require(output.readline(64) == b"ready\n", "Failed to install the test server certificate in tmpfs")
    return context


def network(channel, output):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]

        def connect(command):
            channel.sendall(command.encode("ascii") + b"\n")
            ready, _, _ = select.select([listener, channel], [], [], 35)
            if listener not in ready:
                detail = output.readline(192) if channel in ready else b"timeout"
                raise ValueError(f"No TCP connection from the desktop {detail!r}")
            client, _ = listener.accept()
            client.settimeout(15)
            return client

        with connect(f"exec 3<>/dev/tcp/localhost/{port} && printf 'pond\\n' >&3 && "
                     "IFS= read -r -u 3 reply && exec 3>&- && echo \"$reply\"") as client:
            with client.makefile("rb") as request:
                require(request.readline(16) == b"pond\n", "Wrong Bash request")
                client.sendall(b"desktop\n")
        require(output.readline(64) == b"desktop\n", "Bash did not receive the reply")
        context = local_server(channel, output)
        command = (f"/usr/bin/curl -q --fail --silent --show-error --max-time 15 --http1.1 "
                   f"--cacert /tmp/loopback.pem -o /tmp/download https://127.0.0.1:{port}/desktop && "
                   "echo \"$(< /tmp/download)\"")
        with connect(command) as connection, context.wrap_socket(connection, server_side=True) as client:
            request = b""
            while b"\r\n\r\n" not in request:
                part = client.recv(8192 - len(request))
                require(part, "Truncated or oversized HTTP request")
                request += part
            require(request.startswith(f"GET /desktop HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n".encode("ascii"))
                    and b"\r\nUser-Agent: curl/" in request, "Wrong curl request")
            client.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 12\r\nConnection: close\r\n\r\nHello Linux!")
        require(output.readline(128) == b"Hello Linux!\n", "Missing HTTP response on the mounted desktop")
    print("PASS installed Bash resolved localhost and curl verified a local HTTPS server under the desktop account",
          flush=True)


def exercise(cwd, image, frames, errors, compositor, bash, daemon):
    with shared_root(bash, image, cwd, errors, user="linxnu") as root, session_bus(
            daemon, cwd, errors, identity=session_owner(root, "linxnu"), network=True) as bus, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri, latest=True)
        blank = dismiss(session, stream, next(stream))[:4]
        with fork_connection(root.shell) as peer, command_stream(
                bash, root._replace(shell=peer), cwd, errors, bus=bus, compositor=session) as (channel, shell):
            channel.settimeout(40)
            with channel.makefile("rb") as output:
                for namespace, command in MENUS:
                    channel.sendall(b"printf 'one\\ntwo\\n' | " + command + b" 2>/tmp/menu.err; echo status=$?\n")
                    wait_for_menu(session, stream, blank, namespace)
                    if namespace == "launcher":
                        with command_stream(bash, root, cwd, errors, bus=bus, compositor=session) as (capture, grim):
                            screenshot(capture)
                            require(grim.wait(timeout=30) == 0, "Grim failed")
                    send_input(session.seat, ((1, 108, 1), (1, 108, 0), (1, 28, 1), (1, 28, 0)))
                    choice = output.readline(128)
                    require(choice == b"two\n", f"Unexpected {namespace} selection {choice!r}")
                    require(output.readline(128) == b"status=0\n", f"{namespace} failed after selection")
                    deadline = time.monotonic() + 25
                    while session.request("Layers") != {"Layers": []}:
                        require(time.monotonic() < deadline, f"{namespace} retained its exclusive keyboard layer")
                        time.sleep(0.05)
                    while next(stream).count(blank) < WIDTH * HEIGHT - 1024:
                        require(time.monotonic() < deadline, f"{namespace} left pixels on the desktop")
                network(channel, output)
                channel.sendall(b'test "$USER:$PWD" = linxnu:/home/linxnu && exit 0; exit 1\n')
                require(shell.wait(timeout=40) == 0 and niri.poll() is None, "Lost the Bash account or desktop")


def run(path, *args):
    require(len(args) >= 3, "Expected Niri, Linux root and dbus-daemon")
    commands = [[*args[:-3], Path(binary).resolve()] for binary in args[-3:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        with root_image(path) as image:
            before = digest(path)
            try:
                exercise(cwd, image, frames, errors, *commands)
            except Exception:
                sys.stderr.buffer.write(os.pread(errors.fileno(), 16384, 0))
                raise
            locked(path)
        log = os.pread(errors.fileno(), 1 << 20, 0)
        require(len(re.findall(rb"Wayland client shared [1-9]\d* pools", log)) >= 3, "Missing Wayland buffers")
        require(log.count(b" unmounted, ") == 1 and b"Niri display server=0 frames=" in log, "Unclean menu shutdown")
        require(not os.listdir(cwd) and before == digest(path), "Host directory or Linux image changed")
        print("PASS wmenu and Fuzzel selected two and released the keyboard, Grim captured Niri via Wayland")


if __name__ == "__main__":
    run(Path(sys.argv[1]), *sys.argv[2:])
