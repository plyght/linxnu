import os
import socket
import sys
import tempfile
import time
from pathlib import Path

import app_menu
from desktop_session import captures
from nested import send_input
from quickshell import LAYER
from session import desktop
from winit import CLIENT_CONFIG, HEIGHT, WIDTH, require


def indicator(stream, index, occupied=False, width=WIDTH, *, timeout=20):
    left = 166 if width >= 640 else width // 2 - 25
    focus = bytes.fromhex("f7a6cbff")
    mark = bytes.fromhex("1d1d1dff")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        frame = next(stream)
        rows = [frame[i * width * 4:(i + 1) * width * 4] for i in range(32)]
        fill = []
        for x in (left, left + 26):
            fill.append(sum(row[4*x:4*(x+24)].count(focus) for row in rows))
        x = left + 26 * (index - 1)
        dots = sum(row[4*(x+9):4*(x+15)].count(mark) for row in rows[23:25])
        if fill[index - 1] > 300 and fill[2 - index] < 32 and (dots >= 6 if occupied else dots == 0):
            return frame
    raise ValueError(f"Pond missed workspace {index}, occupied={occupied}, fill={fill}, dots={dots}")


def switch_by_click(session, stream, first_occupied):
    for index in (2, 1, 2, 1):
        x = 178 + 26 * (index - 1)
        send_input(session.seat, ((3, x, 16), (1, 272, 1), (1, 272, 0), (3, WIDTH - 3, HEIGHT // 2)))
        indicator(stream, index, occupied=first_occupied and index == 1)
        active, = [ws for ws in session.request("Workspaces")["Workspaces"] if ws["is_focused"]]
        require(active["idx"] == index, f"Pond click did not activate workspace {index}")
    print("PASS four clicks on Pond workspace buttons changed Niri focus and the active indicator", flush=True)


def switch_window(session, stream, window, focused):
    center = WIDTH // 2
    overlay = dict(LAYER, namespace="linxnu-windows-winit", layer="Overlay", keyboard_interactivity="Exclusive")

    def pixels(frame, x, y, width, height):
        return b"".join(frame[4 * (i * WIDTH + x):4 * (i * WIDTH + x + width)] for i in range(y, y + height))

    def check_list(occupied):
        for _ in range(32):
            frame = next(stream)
            row = pixels(frame, center - 144, 106, 288, 28)
            selected = row.count(bytes.fromhex("f7a6cbff"))
            if (selected > 4000 if occupied else selected == 0) and len(set(memoryview(row).cast("I"))) > 32:
                if session.request("Layers") == {"Layers": [LAYER, overlay]}:
                    return
        raise ValueError(f"Unexpected window picker content, occupied={occupied}")

    title = pixels(focused, center + 100, 6, 150, 20)
    require(len(set(memoryview(title).cast("I"))) > 20, "Missing focused window title")
    app_menu.click(session, 178, 16)
    indicator(stream, 1)
    app_menu.click(session, center + 108, 16)
    check_list(True)
    app_menu.click(session, center + 80, 70)
    check_list(False)
    app_menu.click(session, center - 80, 70)
    check_list(True)
    app_menu.click(session, center, 120)
    for _ in range(32):
        next(stream)
        if session.request("Layers") == {"Layers": [LAYER]}:
            break
    else:
        raise ValueError("Window picker stayed open")
    indicator(stream, 2, True)
    current, = session.request("Windows")["Windows"]
    require(current["id"] == window["id"] and current["is_focused"], "Window picker changed the wrong focus")
    print("PASS Pond filtered windows by workspace and focused the original Weston window by ID", flush=True)


def exercise(cwd, frames, errors, compositor, panel, weston):
    with desktop(compositor, cwd, CLIENT_CONFIG, frames, errors) as (session, niri):
        stream = captures(frames, niri)
        next(stream)
        client, peer = socket.socketpair()
        with client, peer, session.connection() as channel, session.application(
                panel, shell=True, channels={"niri": channel, "apps": peer}) as qs:
            peer.close()
            client.sendall(b'["foot","mg","nnn","weston-simple-shm","weston-simple-egl"]\n')
            indicator(stream, 1)
            send_input(session.seat, ((1, 29, 1), (1, 87, 1), (1, 87, 0), (1, 29, 0)))
            indicator(stream, 2)
            active, = [ws for ws in session.request("Workspaces")["Workspaces"] if ws["is_focused"]]
            require(active["idx"] == 2, "Pond disagreed with Niri after Ctrl+F11")
            with session.application(weston):
                focused = indicator(stream, 2, True)
                window, = session.request("Windows")["Windows"]
                require(window["title"] == "simple-shm" and window["workspace_id"] == active["id"],
                        "Pond marked the wrong workspace occupied")
                switch_window(session, stream, window, focused)
                session.request({"Action": {"CloseWindow": {"id": window["id"]}}})
            indicator(stream, 2)
            session.request({"Action": {"FocusWorkspace": {"reference": {"Index": 1}}}})
            indicator(stream, 1)
            switch_by_click(session, stream, False)
            app_menu.exercise(session, stream, client)
            require(qs.poll() is None and session.request("Layers") == {"Layers": [LAYER]},
                    "Pond lost its layer")
        require(session.request("Layers") == {"Layers": []}, "Pond survived exit")


def run(*args):
    require(len(args) >= 3, "Expected Niri, Quickshell and Weston")
    commands = [[*args[:-3], Path(path).resolve()] for path in args[-3:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            exercise(cwd, frames, errors, *commands)
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:16384])
        require(not os.listdir(cwd), "An app wrote outside Linux RAM")
        require(b"Configuration Loaded" in log and b"Exiting due to IPC request" in log and
                b"simple-shm exiting" in log and b"WARN scene" not in log, "Pond execution failed")
        print("PASS Pond model followed Niri focus and Weston opening and closing on workspace 2")


if __name__ == "__main__":
    run(*sys.argv[1:])
