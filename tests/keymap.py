import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from desktop_session import CLIENT_CONFIG, LAYER, desktop, require


def await_panel(session, process, layers):
    deadline = time.monotonic() + 25
    while session.request("Layers") != {"Layers": layers}:
        require(process.poll() is None and time.monotonic() < deadline, "Quickshell layer did not settle")
        time.sleep(0.02)


def run(*args):
    require(len(args) >= 2, "Expected Niri and Quickshell executables")
    compositor, panel = ([*args[:-2], Path(item).resolve()] for item in args[-2:])
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as errors:
        try:
            with desktop(compositor, cwd, CLIENT_CONFIG, subprocess.DEVNULL, errors) as (session, niri):
                for number in range(8):
                    offset = os.fstat(errors.fileno()).st_size
                    with session.application(panel, shell=True) as qs:
                        await_panel(session, qs, [LAYER])
                    await_panel(session, niri, [])
                    log = os.pread(errors.fileno(), 65536, offset)
                    require(b"Wayland keymap accepted\n" in log and b"file descriptor expected" not in log and
                            b"fatal error" not in log, f"Keymap failed on connection {number + 1}")
            require(not os.listdir(cwd), "Quickshell changed the host directory")
        except Exception:
            size = os.fstat(errors.fileno()).st_size
            sys.stderr.buffer.write(os.pread(errors.fileno(), 8192, max(0, size - 8192)))
            raise
    print("PASS eight Quickshell keyboard maps and layer removals with one live Niri compositor")


if __name__ == "__main__":
    run(*sys.argv[1:])
