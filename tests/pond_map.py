import os
import socket
import sys
import tempfile
from pathlib import Path

import app_menu
from desktop_session import CLIENT_CONFIG, LAYER, WIDTH, captures, desktop, require
from pond_workspace import indicator


def show(session, stream, index, *, window):
    app_menu.click(session, 178 + 26 * (index - 1), 16)
    overlay = dict(LAYER, namespace="linxnu-map-winit", layer="Overlay", keyboard_interactivity="Exclusive")
    for _ in range(48):
        frame = next(stream)
        start = 4 * (171 * WIDTH + 212)
        if max(frame[start:start + 3]) > 32:
            continue
        label = b"".join(frame[4 * (y * WIDTH + 182):4 * (y * WIDTH + 206)] for y in range(62, 82))
        if window:
            visible = len(set(memoryview(label).cast("I"))) > 14
        else:
            visible = sum(min(label[i:i+3]) > 128 for i in range(0, len(label), 4)) >= 8
        if visible and session.request("Layers") == {"Layers": [LAYER, overlay]}:
            return
    raise ValueError("Pond workspace map did not render the window label or application button")


def exercise(cwd, frames, errors, compositor, panel, weston):
    with desktop(compositor, cwd, CLIENT_CONFIG, frames, errors) as (session, niri):
        stream = captures(frames, niri, latest=True)
        next(stream)
        client, peer = socket.socketpair()
        with client, peer, session.connection() as channel, session.application(
                panel, shell=True, channels={"niri": channel, "apps": peer}) as qs:
            peer.close()
            client.settimeout(65)
            client.sendall(b'["weston-simple-shm"]\n')
            indicator(stream, 1, timeout=65)
            app_menu.check_cursor(session, stream)
            show(session, stream, 1, window=False)
            app_menu.click(session, 194, 72)
            app_menu.search_rows(session, stream, 1, 0)
            app_menu.click(session, 96, 120)
            with client.makefile("rb") as commands:
                require(commands.readline(64) == b"weston-simple-shm\n", "Pond requested the wrong application")
            app_menu.closed(session, stream)
            with session.application(weston):
                indicator(stream, 1, True, timeout=65)
                window, = session.request("Windows")["Windows"]
                require(window["title"] == "simple-shm" and window["is_focused"], "Weston did not open")
                show(session, stream, 1, window=True)
                app_menu.click(session, 290, 122)
                indicator(stream, 2, timeout=65)
                active, = [ws for ws in session.request("Workspaces")["Workspaces"] if ws["is_focused"]]
                require(active["idx"] == 2, "Map did not focus the empty workspace")
                show(session, stream, 2, window=True)
                app_menu.click(session, 194, 72)
                indicator(stream, 1, True, timeout=65)
                chosen, = session.request("Windows")["Windows"]
                require(chosen["id"] == window["id"] and chosen["is_focused"], "Map selected the wrong window")
                session.request({"Action": {"CloseWindow": {"id": window["id"]}}})
            indicator(stream, 1, timeout=65)
            require(qs.poll() is None and session.request("Layers") == {"Layers": [LAYER]},
                    "Pond map stayed open or closed its panel")
        require(session.request("Layers") == {"Layers": []}, "Pond survived exit")


def run(*args):
    require(len(args) >= 3, "Expected Niri, EGL Quickshell and Weston")
    commands = [[*args[:-3], Path(path).resolve()] for path in args[-3:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            exercise(cwd, frames, errors, *commands)
        finally:
            log = os.pread(errors.fileno(), 1 << 20, 0)
            sys.stderr.buffer.write(log[:16384])
        require(not os.listdir(cwd), "An app wrote outside Linux RAM")
        require(b"Configuration Loaded" in log and b"Exiting due to IPC request" in log and
                b"simple-shm exiting" in log and b"WARN scene" not in log, "Pond execution failed")
        print("PASS EGL Pond map launched Weston, switched workspaces and focused the same window by ID")


if __name__ == "__main__":
    run(*sys.argv[1:])
