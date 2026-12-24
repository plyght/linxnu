import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from desktop_packages import ROOT, read

CONFIG = b"""layout {
    gaps 12
    border {
        width 3
        active-color "#668aff"
    }
}
workspace "One"
binds {
    Mod+T { spawn "foot"; }
}
"""

VERSIONS = {
    "niri": b"niri 26.04 (v26.04-modified)\n",
    "quickshell": b"Quickshell 0.3.2 (revision , distributed by Arch Linux)\n",
}


def run(command, directory, data=b"", status=0):
    env = {k: os.environ[k] for k in ("PATH", "LD_LIBRARY_PATH", "QEMU_LD_PREFIX") if k in os.environ}
    env.update(HOME=str(directory), XDG_RUNTIME_DIR=str(directory), LANG="C")
    result = subprocess.run(command, input=data, capture_output=True, timeout=60, cwd=directory, env=env)
    if result.returncode != status:
        raise SystemExit(f"{command} returned {result.returncode}, expected {status}, "
                         f"{result.stdout[-512:]!r} {result.stderr[-512:]!r}")
    return result.stdout, result.stderr


def verify(reference, runner, directory):
    if reference:
        ld = directory / "ld-linux-aarch64.so.1"
        ld.write_bytes(read("usr/lib/" + ld.name))
        ld.chmod(0o700)
        lib = (ROOT / "usr/lib").absolute()
        runner = [*runner, ld, "--inhibit-cache", "--library-path", f"{lib}:{lib}/libproxy"]

    def program(name):
        if reference:
            read("usr/bin/" + name)
            return [*runner, "--argv0", "/usr/bin/" + name, (ROOT / "usr/bin" / name).absolute()]
        return [*runner, Path("build", "desktop-" + name).absolute()]

    for name, version in VERSIONS.items():
        command = program(name)
        out, err = run([*command, "--version"], directory)
        if out != version or err:
            raise SystemExit(f"Unexpected {name} version response {out[:500]!r} {err[:500]!r}")
        out, err = run([*command, "--help"], directory)
        expected = (b"validate", b"Communicate", b"config") if name == "niri" else (
            b"shell.qml", b"quickshell instances", b"ipc")
        if err or not all(item in out for item in expected):
            raise SystemExit(f"Unexpected {name} help {out[:500]!r} {err[:500]!r}")
        print("PASS", version.decode().strip(), "and command line help", flush=True)

    out, err = run([*program("quickshell"), "--linxnu-invalid"], directory, status=109)
    if out or b"--linxnu-invalid" not in err or b"--help" not in err:
        raise SystemExit("Unexpected Quickshell exception path")
    print("PASS Quickshell reported the invalid argument and returned 109", flush=True)
    command = program("niri")
    path = directory / "config.kdl"
    args = ["validate", "--config", path.name]
    for data, status in ((CONFIG, 0), (b"layout { gaps -87; }\n", 1),
                         (b"binds { Mod+T { this-action-does-not-exist; }; }\n", 1), (b"layout {\n", 1)):
        if reference:
            path.write_bytes(data)
            out, err = run([*command, *args], directory, status=status)
            path.unlink()
        else:
            out, err = run([*command, "--ram-file", path.name, "--", *args], directory, data, status)
        if out or (b"config is valid" if not status else b"error parsing") not in err:
            raise SystemExit(f"Unexpected config response {out[:400]!r} {err[:400]!r}")
        if path.exists():
            raise SystemExit("Configuration leaked into the host directory")
    if not reference:
        run([*command, "--ram-file", "../config.kdl", "--", *args], directory, CONFIG, 64)
        run([*command, "--ram-file", "/config.kdl", "--", *args], directory, CONFIG, 64)
        out, err = run([*command, *args], directory, status=1)
        if out or b"No such file" not in err:
            raise SystemExit("RAM-only configuration survived process exit")
    print("PASS Niri parsed the desktop config and rejected invalid gaps, action and syntax")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("reference", "hosted"):
        raise SystemExit("Use reference|hosted [runner]")
    with tempfile.TemporaryDirectory() as scratch:
        verify(sys.argv[1] == "reference", sys.argv[2:], Path(scratch).resolve())
