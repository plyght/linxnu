import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from desktop_packages import download, pins, read, regular, require
from fetch import CACHE, KEYRING, checked, members, verify

ROOT = Path("build")
KEYMAP = ROOT / "keymap.xkb"
ARCHIVE = ROOT / "desktop-assets.bin"
ARCHIVE_DIGEST = "2cd21c82a8e63806a90c1d3ac6f24fb7f649d712c1a291e83e7470ac1107ecdd"
MAP_DIGEST = "72475148d2f3e3d3574a6c07ec8818c43334d4681008b974e49bd27c016e43d0"
XKB = "extra/xkeyboard-config-2.49-1-any.pkg.tar.xz"
XKB_LINK = Path("usr/share/X11/xkb")
XKB_TARGET = Path("usr/share/xkeyboard-config-2")
FONTS = "extra/ttf-dejavu-2.37+18+g9b5d1b2f-8-any.pkg.tar.xz"
X11 = "extra/libx11-1.8.14-1-aarch64.pkg.tar.xz"
COMPILER = "extra/libxkbcommon-1.13.3-1-aarch64.pkg.tar.xz"
MATCH = "extra/fontconfig-2:2.18.4-1-aarch64.pkg.tar.xz"
PINS = {
    XKB: (853120, "56e9d10d3beaa0f868c88af397818ff8bd080a7563e39dfdf748d76168e89f7f",
          "7c328e48e875b4b6623101f6521047d71434c566ab1351583540bfb20ca039e3"),
    FONTS: (2476332, "4946f46257914f16fc61481766d2dd767963b64f58fdcb09ce6210624bce4830",
            "f771f80d999abe0c166600a0780d2c19971c503d14f979168873e4e5762525ba"),
}
XKB_FILES = {
    "rules": ("evdev",),
    "keycodes": ("evdev", "aliases"),
    "types": ("complete", "basic", "pc", "iso9995", "extra", "level5", "numpad", "mousekeys"),
    "compat": ("complete", "basic", "ledcaps", "lednum", "ledscroll", "iso9995", "mousekeys",
               "accessx", "misc", "xfree86", "level5", "caps"),
    "symbols": ("inet", "keypad", "pc", "srvr_ctrl", "us"),
}
RESOURCES = {
    XKB: ["usr/share/xkeyboard-config-2/" + folder + "/" + name
          for folder, names in XKB_FILES.items() for name in names] + ["usr/share/licenses/xkeyboard-config/COPYING"],
    X11: ["usr/share/X11/locale/" + p for p in ("compose.dir", "locale.alias", "en_US.UTF-8/Compose")]
         + ["usr/share/licenses/libx11/COPYING"],
    FONTS: ["usr/share/fonts/TTF/DejaVuSans.ttf", "usr/share/fonts/TTF/DejaVuSansMono.ttf",
            "usr/share/licenses/ttf-dejavu/LICENSE"],
}
PROGRAMS = {
    COMPILER: ["usr/lib/xkbcommon/xkbcli-compile-keymap", "usr/lib/xkbcommon/xkbcli-compile-compose"],
    MATCH: ["usr/bin/fc-match"],
}
LIBRARIES = (
    "ld-linux-aarch64.so.1", "libc.so.6", "libm.so.6", "libxkbcommon.so.0",
    "libfontconfig.so.1", "libfreetype.so.6", "libexpat.so.1", "libz.so.1", "libbz2.so.1.0",
    "libpng16.so.16", "libbrotlidec.so.1", "libbrotlicommon.so.1",
)
CONFIG = b"""<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <dir>/usr/share/fonts/TTF</dir>
  <cachedir>/tmp/fontconfig</cachedir>
  <alias><family>sans-serif</family><prefer><family>DejaVu Sans</family></prefer></alias>
  <alias><family>serif</family><prefer><family>DejaVu Sans</family></prefer></alias>
  <alias><family>monospace</family><prefer><family>DejaVu Sans Mono</family></prefer></alias>
</fontconfig>
"""


def package(work, key, offline):
    size, digest, signature = PINS[key] if key in PINS else pins(key)
    archive = download(work, key, size, digest, offline)
    detached = download(work, key + ".sig", 566, signature, offline)
    data = regular(archive, size, digest)
    verify(work, key, data, regular(detached, 566, signature))
    return data


def resources(work, offline):
    package(work, KEYRING, offline)
    result = {"etc/fonts/fonts.conf": CONFIG}
    for key, names in RESOURCES.items():
        for source, data in members(package(work, key, offline), names).items():
            name = source.replace("usr/share/xkeyboard-config-2/", "usr/share/X11/xkb/")
            require(name not in result and 0 < len(data) <= 1 << 20, "invalid resource")
            result[name] = data
    return result


def serialize(files, offsets=None):
    entries = {"tmp": b"", "tmp/fontconfig": b""}
    for name, data in files.items():
        path = Path(name)
        require(path.parts and not path.is_absolute() and str(path) == name and "\0" not in name
                and not any(part.startswith(".") for part in path.parts), "invalid resource path")
        require(0 < len(data) <= 1 << 20 and name not in entries, "invalid resource")
        for ancestor in path.parents:
            if str(ancestor) != ".":
                require(str(ancestor) not in files, "file as parent")
                entries[str(ancestor)] = b""
        entries[name] = data
    payload = bytearray()
    for path, data in sorted(entries.items()):
        name = ("/" + path).encode("ascii") + b"\0"
        require(len(name) <= 96, "long resource path")
        payload += struct.pack("<HI", len(name), len(data)) + name
        if offsets is not None and data:
            offsets[path] = len(payload)
        payload += data
    return bytes(payload)


def archive(files):
    return checked(serialize(files), ARCHIVE_DIGEST, "desktop resources")


def compile_keymap(work, files, runner, offline):
    root = work / "root"
    lib = work / "lib"
    lib.mkdir()
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
    (root / "tmp/fontconfig").mkdir(parents=True)
    for name in LIBRARIES:
        (lib / name).write_bytes(read("usr/lib/" + name))
    ld = lib / LIBRARIES[0]
    ld.chmod(0o700)
    for key, names in PROGRAMS.items():
        for name, data in members(package(work, key, offline), names).items():
            (work / Path(name).name).write_bytes(data)

    def run(name, *args):
        cmd = [*runner, ld, "--inhibit-cache", "--library-path", lib, work / name, *args]
        env = {"PATH": os.environ["PATH"], "LANG": "C", "HOME": str(root),
               "FONTCONFIG_SYSROOT": str(root), "FONTCONFIG_FILE": "/etc/fonts/fonts.conf",
               "FONTCONFIG_PATH": "/etc/fonts"}
        result = subprocess.run(cmd, capture_output=True, cwd=work, env=env, timeout=30)
        require(result.returncode == 0 and not result.stderr, f"{name} failed {result.stderr[:512]!r}")
        return result.stdout

    options = ("--include", root / "usr/share/X11/xkb", "--format", "v1")
    data = run("xkbcli-compile-keymap", "--rules", "evdev", "--model", "pc105", "--layout", "us", *options)
    checked(data, MAP_DIGEST, "US XKB keymap")
    output = work / KEYMAP.name
    output.write_bytes(data)
    run("xkbcli-compile-keymap", "--test", *options, "--keymap", output)
    run("xkbcli-compile-compose", "--test", root / "usr/share/X11/locale/en_US.UTF-8/Compose")
    for name, font in (("sans-serif", "DejaVuSans.ttf"), ("monospace", "DejaVuSansMono.ttf")):
        actual = run("fc-match", "--format", "%{file}", name)
        require(actual == b"/usr/share/fonts/TTF/" + font.encode(), "unexpected font")
    output.replace(KEYMAP)
    print("Verified XKB v1 evdev pc105 US, Compose, DejaVu Sans and Mono")


def assemble(work, data, target, linux, blob=ARCHIVE):
    regular(KEYMAP, 71416, MAP_DIGEST)
    output = work / blob.name
    output.write_bytes(data)
    output.replace(blob)
    section = ".section .rodata" if linux else ".section __TEXT,__const"
    assembly = work / "assets.s"
    with assembly.open("x") as out:
        print(section, file=out)
        for name, path in (("assets", blob), ("keymap", KEYMAP)):
            print(f".p2align 3\n.globl _lx_{name}\n_lx_{name}:", file=out)
            print(f'.incbin "{path}"', file=out)
            if name == "keymap":
                print(".byte 0", file=out)
            print(f".globl _lx_{name}_end\n_lx_{name}_end:", file=out)
    assembly.replace(target)


def build(args):
    offline = args[:1] == ["--offline"]
    if offline:
        args = args[1:]
    compiler = args[:1] == ["--keymap"]
    require(compiler or len(args) in (1, 2) and args[1:] in ([], ["--linux"]) and args[0].endswith(".s"),
            "Use [--offline] --keymap [runner] or [--offline] output.s [--linux]")
    require(not any(p.is_symlink() for p in (CACHE, *CACHE.parents)), "redirected package cache")
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE) as folder:
        work = Path(folder).resolve()
        files = resources(work, offline)
        data = archive(files)
        if compiler:
            compile_keymap(work, files, args[1:], offline)
        else:
            assemble(work, data, Path(args[0]), "--linux" in args[1:])
            print(f"Verified {len(files)} desktop resources, {len(data)} bytes")


if __name__ == "__main__":
    build(sys.argv[1:])
