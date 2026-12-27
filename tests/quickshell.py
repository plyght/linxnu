import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from winit import same_text_pixels
from nested import ARCH, HEIGHT, ROOT, SIZE, WIDTH, capture, launch, query, read, require
import qt

LAYER = {"namespace": "quickshell", "output": "winit", "layer": "Top", "keyboard_interactivity": "None"}


def panels(frames, process):
    deadline = time.monotonic() + 30
    offset = 0
    while time.monotonic() < deadline:
        require(process.poll() is None, "Niri exited before the panel test finished")
        data = os.pread(frames.fileno(), SIZE, offset)
        if len(data) < SIZE:
            time.sleep(0.02)
            continue
        offset += SIZE
        require(struct.unpack_from("<4I", data) == (WIDTH, HEIGHT, 0, 1), "Wrong Niri frame format")
        yield data[16:16 + 32 * WIDTH * 4]
    raise TimeoutError("Quickshell failed to repaint")


def check_clock(stream, width=WIDTH):
    background = bytes.fromhex("372315ff")
    accent = bytes.fromhex("b6dc50ff")
    foreground = bytes.fromhex("fff1e9ff")
    first = None
    for data in stream:
        if not data.startswith(background):
            continue
        rows = [data[i:i + width * 4] for i in range(0, len(data), width * 4)]
        geometry = b"".join(row[:min(width * 2, 640)] for row in rows)
        clock = b"".join(row[-min(width * 2, 480):] for row in rows)
        require(geometry.count(accent) >= 64 and geometry.count(foreground) >= 8 and
                clock.count(accent) >= 8, "Missing monitor icon, screen size or clock text")
        if first is None:
            first = geometry, clock
        else:
            require(same_text_pixels(geometry, first[0]), "Screen size changed")
            if not same_text_pixels(clock, first[1]):
                return
    raise ValueError("Clock did not advance")


def run_panel(process, ipc, work, frames, env, runner, errors):
    display, = [path for path in work.glob("wayland-*") if path.is_socket()]
    require(query(ipc, "Layers") == {"Layers": []}, "Unexpected initial layers")
    client = {name: env[name] for name in ("LANG", "PATH", "HOME", "XDG_RUNTIME_DIR", "XDG_CACHE_HOME",
              "XDG_SESSION_TYPE", "XCOMPOSEFILE", "XKB_CONFIG_ROOT", "FONTCONFIG_FILE", "LD_LIBRARY_PATH",
              "QEMU_LD_PREFIX") if name in env}
    client.update(LC_CTYPE="C.utf8", LOCPATH=str(work / "usr/lib/locale"),
                  WAYLAND_DISPLAY=display.name, QT_PLUGIN_PATH=str(work / "usr/lib/qt6/plugins"),
                  QT_QPA_PLATFORM="wayland", QT_QUICK_BACKEND="software", QSG_RENDER_LOOP="basic",
                  QV4_FORCE_INTERPRETER="1", QML_DISABLE_DISK_CACHE="1", QT_WAYLAND_DISABLE_WINDOWDECORATION="1",
                  QS_DISABLE_CRASH_HANDLER="1", QS_DISABLE_DMABUF="1", QS_DISABLE_FILE_WATCHER="1")
    read("usr/bin/quickshell")
    if (work / "usr/lib/qt6/qml/QtCore/qmldir").is_file():
        client.update(LINXNU_POND="1", QML_IMPORT_PATH=str(work / "usr/lib/qt6/qml"))
    command = [*runner, work / "ld-linux-aarch64.so.1", "--inhibit-cache", "--library-path",
               f"{work}/usr/lib:{ARCH}:{ARCH}/libproxy", (ROOT / "usr/bin/quickshell").absolute(), "--no-color"]
    stream = panels(frames, process)
    original = next(stream)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as pipe:
        pipe.connect(str(display))
        env = dict(client, WAYLAND_SOCKET=str(pipe.fileno()), QS_CONFIG_PATH=str(work / qt.CONFIG))
        with launch(command, cwd=work, env=env, pass_fds=[pipe.fileno()], stdin=subprocess.DEVNULL,
                    stdout=errors, stderr=errors) as child:
            pipe.close()
            check_clock(stream)
            require(query(ipc, "Layers") == {"Layers": [LAYER]}, "Wrong Quickshell layer")
            subprocess.run([*command, "kill", "--pid", str(child.pid)], cwd=work, env=client,
                           stdin=subprocess.DEVNULL, stdout=errors, stderr=errors, timeout=15, check=True)
            require(child.wait(timeout=10) == 0, "Quickshell exited uncleanly")
    next(data for data in stream if data == original)
    require(query(ipc, "Layers") == {"Layers": []}, "Quickshell layer survived exit")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as control:
        control.settimeout(10)
        control.connect(str(ipc))
        control.sendall(b'{"Action":{"Quit":{"skip_confirmation":true}}}\n')
        control.shutdown(socket.SHUT_WR)
        control.recv(1024)
    require(process.wait(timeout=15) == 0, "Niri exited uncleanly")


def run(runner, source=None):
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        work = Path(tmp).resolve()
        qt.stage(work, False, source)
        qt.graph(work, source is not None)
        try:
            capture("mesa", runner, work, frames, errors, True, False, panel=run_panel)
        except Exception:
            errors.seek(max(0, os.fstat(errors.fileno()).st_size - 4096))
            sys.stderr.buffer.write(errors.read(4096))
            raise
    print("PASS Arch ARM64 Quickshell on Niri, top layer, screen size, ticking clock and clean exit")


if __name__ == "__main__":
    runner = sys.argv[1:]
    source = None
    if len(runner) >= 2 and runner[0] == "--pond":
        source, runner = runner[1], runner[2:]
    if runner:
        runner[0] = shutil.which(runner[0]) or runner[0]
    run(runner, source)
