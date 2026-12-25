import contextlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from desktop_packages import ROOT, read
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wayland"))
from load import PROGRAMS, digest

MESA = Path(os.environ.get("LINXNU_MESA_ROOT", "/usr")).resolve()
LIB = MESA / "lib/aarch64-linux-gnu"
ARCH = (ROOT / "usr/lib").absolute()
WIDTH, HEIGHT = 256, 192
SIZE = 16 + WIDTH*HEIGHT*4


def require(ok, why):
    if not ok:
        raise ValueError(why)


def environment(work, mode, guest, fonts=None):
    if fonts is None:
        fonts = work / "fonts"
        fonts.mkdir()
        shutil.copyfile("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", fonts / "DejaVuSans.ttf")
    config = work / "fonts.conf"
    config.write_text(f"<fontconfig><dir>{fonts}</dir><cachedir>{work}/cache</cachedir></fontconfig>")
    env = {k: os.environ[k] for k in ("LD_LIBRARY_PATH", "QEMU_LD_PREFIX") if k in os.environ}
    env.update(HOME=str(work), PATH=str(work), LANG="C", FONTCONFIG_FILE=str(config),
               XDG_RUNTIME_DIR=str(work), XDG_CACHE_HOME=str(work), XDG_SESSION_TYPE="wayland",
               WAYLAND_DISPLAY="linxnu-private", WAYLAND_SOCKET=str(guest.fileno()),
               LIBGL_ALWAYS_SOFTWARE="1", GALLIUM_DRIVER="softpipe", MESA_SHADER_CACHE_DISABLE="1",
               EGL_PLATFORM="wayland" if mode == "mesa" else "surfaceless",
               LIBGL_DRIVERS_PATH=str(LIB / "dri"),
               __EGL_VENDOR_LIBRARY_FILENAMES=str(MESA / "share/glvnd/egl_vendor.d/50_mesa.json"))
    if mode == "direct":
        env["LINXNU_DIRECT"] = "1"
    return env


def command(work, mode, runner, client, keyboard):
    ld = work / "ld-linux-aarch64.so.1"
    ld.write_bytes(read("usr/lib/" + ld.name))
    ld.chmod(0o700)
    read("usr/bin/niri")
    read("usr/lib/libwayland-client.so.0")
    for name in ("libGLESv2.so.2", "libGLdispatch.so.0", "libwayland-egl.so.1"):
        (work / name).symlink_to((LIB / name).resolve(strict=True))
    native = (LIB / "libEGL.so.1").resolve(strict=True)
    (work / "libEGL-native.so").symlink_to(native)
    bridge = Path("build/nested-egl.so").resolve(strict=True)
    (work / "libEGL.so.1").symlink_to(native if mode == "mesa" else bridge)
    preload = ["--preload", str(bridge)] if mode == "direct" else []
    config = work / "config.kdl"
    settings = 'workspace "One"\n'
    if client:
        settings += "animations {\n    off\n}\nhotkey-overlay {\n    skip-at-startup\n}\n"
    if keyboard:
        settings += "binds {\n    Ctrl+F11 { focus-workspace 2; }\n}\n"
    config.write_text(settings)
    return [*runner, ld, "--inhibit-cache", *preload, "--library-path",
            f"{work}:{ARCH}:{ARCH}/libproxy:{LIB}", (ROOT / "usr/bin/niri").absolute(), "--config", config]


def read_message(stream):
    line = stream.readline(65537)
    require(line.endswith(b"\n") and len(line) <= 65536, "Invalid Niri IPC reply size")
    return json.loads(line)


@contextlib.contextmanager
def request_stream(endpoint, request):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as ipc:
        ipc.settimeout(30)
        ipc.connect(str(endpoint))
        ipc.sendall(json.dumps(request).encode() + b"\n")
        with ipc.makefile("rb") as stream:
            reply = read_message(stream)
            require(list(reply) == ["Ok"], f"Niri rejected {request}")
            yield reply["Ok"], stream


def query(endpoint, request):
    with request_stream(endpoint, request) as (reply, _):
        return reply


def client_command(runner):
    root = Path("build/wayland").absolute()
    loader = root / "lib/ld-musl-aarch64.so.1"
    client = root / "usr/bin/weston-simple-shm"
    lib = root / "usr/lib"
    for name, path in (("musl", loader), ("weston", client), ("client", lib / "libwayland-client.so.0"),
                       ("ffi", lib / "libffi.so.8")):
        digest(path.read_bytes(), PROGRAMS[name][0], name)
    return [*runner, loader, "--library-path", lib, client]


def send_input(channel, events):
    for kind, code, value in events:
        now = time.monotonic_ns()
        channel.sendall(struct.pack("<qqHHi", now//1000000000, now//1000%1000000, kind, code, value))


def pick_window(ipc, channel, window):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as pick:
        pick.settimeout(10)
        pick.connect(str(ipc))
        pick.sendall(b'"PickWindow"\n')
        require(any(w["id"] == window["id"] for w in query(ipc, "Windows")["Windows"]),
                "Weston disappeared before click")
        send_input(channel, ((3, 210, 165), (3, 65, 75), (2, 8, 128), (2, 6, -160),
                             (1, 272, 1), (1, 272, 0), (3, 65535, 0)))
        with pick.makefile("rb") as stream:
            selected = read_message(stream)["Ok"]["PickedWindow"]
            require(selected and selected["id"] == window["id"] and selected["pid"] == window["pid"],
                    "Pointer click missed the focused Weston window")


def run_client(process, ipc, work, env, runner, errors, keyboard):
    displays = [p for p in work.glob("wayland-*") if p.is_socket()]
    require(len(displays) == 1 and query(ipc, "Windows") == {"Windows": []}, "Expected empty nested display")
    keys = ("PATH", "LANG", "HOME", "XDG_RUNTIME_DIR", "LD_LIBRARY_PATH", "QEMU_LD_PREFIX")
    child_env = {k: env[k] for k in keys if k in env}
    child_env["WAYLAND_DISPLAY"] = displays[0].name
    with request_stream(ipc, "EventStream") as (reply, stream):
        require(reply == "Handled", "No Niri events")
        with launch(client_command(runner), cwd=work, env=child_env, stdin=subprocess.DEVNULL,
                    stdout=errors, stderr=errors) as child:
            for _ in range(64):
                event = read_message(stream)
                if "WindowOpenedOrChanged" not in event:
                    continue
                window = event["WindowOpenedOrChanged"]["window"]
                require(window["pid"] == child.pid and window["title"] == "simple-shm" and
                        window["app_id"] == "org.freedesktop.weston.simple-shm", "Wrong nested client")
                if window["is_focused"]:
                    break
            else:
                raise ValueError("Niri did not focus Weston")
            if keyboard:
                pick_window(ipc, keyboard, window)
            require(process.wait(timeout=30) == 0, "Niri did not exit cleanly")
            require(child.wait(timeout=10) == 0, "Weston did not exit cleanly")


def switch_by_keyboard(ipc, keyboard, workspace):
    with request_stream(ipc, "EventStream") as (reply, stream):
        require(reply == "Handled", "No Niri workspace events")
        send_input(keyboard, ((1, 29, 1), (1, 87, 1), (1, 87, 0), (1, 29, 0)))
        for _ in range(64):
            event = read_message(stream)
            if "WorkspaceActivated" in event:
                require(event["WorkspaceActivated"] == {"id": workspace, "focused": True},
                        "Wrong workspace after Ctrl+F11")
                return
        raise ValueError("Keyboard failed to wake idle Niri")


def exercise(process, work, frames, client, env, runner, errors, keyboard, panel=None):
    end = time.monotonic()+90
    while time.monotonic() < end:
        require(process.poll() is None, "Niri exited before IPC")
        paths = list(work.glob("niri.wayland-*.sock"))
        if len(paths) == 1 and paths[0].is_socket() and os.fstat(frames.fileno()).st_size >= SIZE:
            break
        time.sleep(0.02)
    else:
        raise TimeoutError("Niri startup timed out")
    ipc = paths[0]
    require(query(ipc, "Version") == {"Version": "26.04 (v26.04-modified)"}, "Wrong Niri version")
    outputs = query(ipc, "Outputs")["Outputs"]
    require(list(outputs) == ["winit"], "Expected one nested Winit output")
    output = outputs["winit"]
    mode = output["modes"][output["current_mode"]]
    require((mode["width"], mode["height"]) == (WIDTH, HEIGHT), "Unexpected negotiated mode")
    spaces = query(ipc, "Workspaces")["Workspaces"]
    require(any(s["idx"] == 1 and s["is_active"] and s["name"] == "One" for s in spaces)
            and any(s["idx"] == 2 and not s["is_active"] for s in spaces), "Missing Niri workspaces")
    if panel:
        return panel(process, ipc, work, frames, env, runner, errors)
    if client:
        return run_client(process, ipc, work, env, runner, errors, keyboard)
    if keyboard:
        switch_by_keyboard(ipc, keyboard, next(s["id"] for s in spaces if s["idx"] == 2))
    else:
        action = {"Action": {"FocusWorkspace": {"reference": {"Index": 2}}}}
        require(query(ipc, action) == "Handled", "Niri rejected workspace change")
    require(process.wait(timeout=30) == 0, "Niri did not exit cleanly")


@contextlib.contextmanager
def launch(command, **options):
    with subprocess.Popen(command, **options) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                process.kill()


def capture(mode, runner, work, frames, errors, client, keyboard, panel=None):
    command_line = command(work, mode, runner, client, keyboard)
    with contextlib.ExitStack() as stack:
        host, guest = map(stack.enter_context, socket.socketpair())
        env = environment(work, mode, guest, work / "usr/share/fonts/TTF" if panel else None)
        if panel:
            env.update(XKB_CONFIG_ROOT=str(work / "usr/share/X11/xkb"),
                       XCOMPOSEFILE=str(work / "usr/share/X11/locale/en_US.UTF-8/Compose"))
        if mode == "direct" and client:
            env["MESA_GLES_VERSION_OVERRIDE"] = "3.0"
            env["MESA_EXTENSION_OVERRIDE"] = "-GL_OES_EGL_image_external -GL_OES_EGL_image_external_essl3"
        fds = [guest.fileno()]
        trigger = None
        if keyboard:
            trigger, events = map(stack.enter_context, socket.socketpair(type=socket.SOCK_DGRAM))
            env["LINXNU_INPUT"] = str(events.fileno())
            if client:
                env["LINXNU_PICK_WINDOW"] = "1"
            fds.append(events.fileno())
        if mode != "direct":
            option = "--panel-reference" if panel else "--reference"
            server = stack.enter_context(launch([Path("build/wayland-check").absolute(), option],
                                                cwd=work, stdin=host, stdout=frames, stderr=errors))
        process = stack.enter_context(launch(command_line, cwd=work, env=env, pass_fds=fds,
                                             stdin=host if mode == "direct" else subprocess.DEVNULL,
                                             stdout=frames if mode == "direct" else errors, stderr=errors))
        host.close()
        guest.close()
        if keyboard:
            events.close()
        exercise(process, work, frames, client, env, runner, errors, trigger, panel)
        if mode != "direct":
            require(server.wait(timeout=10) == 0, "Wayland server exited uncleanly")


def validate(mode, data, log, client, keyboard, count):
    require(len(data) == count*SIZE, f"Expected {count} untruncated Niri frames")
    frames = []
    for offset in range(0, len(data), SIZE):
        require(struct.unpack_from("<IIII", data, offset) == (WIDTH, HEIGHT, 0, 1), "Wrong frame metadata")
        frame = data[offset+16:offset+SIZE]
        if (offset and not keyboard) or (not offset and not client):
            require(len(set(struct.iter_unpack("<I", frame))) > 64, "Missing rendered Niri content")
        frames.append(frame)
    if client:
        require(b"simple-shm exiting" in log, "Missing Weston shutdown")
        repaints = 0
        for a, b in zip(frames, frames[1:]):
            changed = sum(x != y for x, y in zip(struct.iter_unpack("<I", a), struct.iter_unpack("<I", b)))
            if changed > 2048:
                repaints += 1
        require(repaints >= 2, "Expected an animated Weston window")
    else:
        require(len(set(frames)) > 1, "Workspace change did not repaint")
    require(b"ERROR" not in log and b"panicked" not in log, "Niri renderer error")
    if mode == "mesa":
        require(b"Wayland EGL shutdown" not in log, "Reference used the bridge")
    else:
        label = b"direct buffers" if mode == "direct" else b"wl_shm"
        require(b"EGL_EXT_platform_wayland display and window via eglGetProcAddress" in log and
                b"Wayland GLES renderer softpipe" in log and b"Wayland EGL shutdown with " + label in log,
                "Missing EGL platform or clean shutdown")
    if mode == "direct":
        if client:
            require(b"Wayland GLES using sampler2D without GL_OES_EGL_image_external" in log,
                    "Missing shared-memory shader fallback")
        result = re.findall(rb"Wayland GPU buffers (\d+) submitted, (\d+) released, (\d+) callbacks, "
                            rb"(\d+) peak in flight", log)
        require(len(result) == 1, "Missing buffer lifetime result")
        sent, released, callbacks, peak = map(int, result[0])
        require(count <= sent <= count+2 and sent == released == callbacks and 1 <= peak <= 2, "GPU buffer leak")
    return frames[:2] if client else frames[:1]


def run(mode, runner, client, keyboard=False):
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        try:
            capture(mode, runner, Path(tmp).resolve(), frames, errors, client, keyboard)
            frames.seek(0)
            errors.seek(0)
            count = 12 if client and keyboard else 3
            return validate(mode, frames.read(count*SIZE+1), errors.read(1 << 20), client, keyboard, count)
        except Exception:
            errors.seek(max(0, os.fstat(errors.fileno()).st_size - 3000))
            sys.stderr.buffer.write(errors.read(3000))
            raise


if __name__ == "__main__":
    runner = sys.argv[1:]
    if runner:
        runner[0] = shutil.which(runner[0]) or runner[0]
    for client in (False, True):
        label = "focused Alpine Weston window" if client else "workspace switch"
        baseline = run("mesa", runner, client)
        print(f"PASS Arch ARM64 Niri 26.04 on Mesa Wayland, IPC and {label}", flush=True)
        for mode in ("wl_shm", "direct"):
            require(run(mode, runner, client) == baseline, f"Niri frames changed on {mode}")
            pixels = "desktop and app pixels match" if client else "startup pixels match"
            print(f"PASS Niri {mode}, {label}, {pixels}, repaint and clean shutdown", flush=True)
    run("direct", runner, False, keyboard=True)
    print("PASS XKBv1 Ctrl+F11 changed the focused workspace while Niri was idle", flush=True)
    run("direct", runner, True, keyboard=True)
    print("PASS Niri PickWindow confirmed a pointer click on the focused Weston window", flush=True)
