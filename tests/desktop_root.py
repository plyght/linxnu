import mmap
import shutil
import struct
import sys
import tempfile
from pathlib import Path

from btrfs import changed
from niri_root import EXPECTED, FRESH, SCRIPT, change, session

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from clients import applications
from catalog import ELFS, ROOT
from compose import python_files, shell_files
from elf import PYTHON_EXTENSIONS, load, require
from roots import BLOCK, chunks, inline_programs

BASE = Path("build/desktop-roots")
ADDITIONAL = rb"""set -eu
bashbug --version
for script in /bin/bashbug ./bashbug; do
    if (cd /usr/bin && "$script" --invalid 2>/tmp/script-error); then exit 19; else status=$?; fi
    test "$status" = 2
    case "$(cat /tmp/script-error)" in *"Usage: $script "*) echo "$script status=$status";; *) exit 20;; esac
done
/usr/bin/sh -c 'echo "$0:$1"' alias 'two words'
python3.14-config --prefix --extension-suffix
(
cd /tmp
if pydoc3.14 /tmp/note.py >/dev/null 2>&1; then exit 22; else test "$?" = 126; fi
help=$(PYTHONHOME=/tmp PYTHONPATH=/tmp pydoc3.14 str.split)
test "$PWD" = /tmp
case "$help" in *"Help on method descriptor split in str:"*"sep=None, maxsplit=-1"*) echo "pydoc ready";; *) exit 21;; esac
)
printf '%s\n' '[1,2,3,4]' | python3.14 -ISB -c '
import posix
path = "/usr/lib/python3.14/lib-dynload/math.cpython-314-aarch64-linux-gnu.so"
with open(path, "rb") as stream:
    data = stream.read()
assert data.startswith(b"\x7fELF") and len(data) == posix.stat(path).st_size
import array, json, math, struct, sys, _json, _struct
with open(math.__file__, "rb") as stream:
    assert stream.read() == data
for module in (array, math, _json, _struct):
    assert module.__file__ == "/usr/lib/python3.14/lib-dynload/" + module.__name__ + ".cpython-314-aarch64-linux-gnu.so"
assert json.decoder.scanstring is _json.scanstring and struct.pack is _struct.pack
values = array.array("I", json.load(sys.stdin))
mean = struct.unpack(">f", struct.pack(">f", math.fsum(values) / len(values)))[0]
print(json.dumps({"norm2": math.fsum(v*v for v in values), "mean": mean}))'
python3.14 -I -B -S -c '
import posix as os
for name, flags in (("x" * 250, 0), ("bad", 4)):
    try:
        os.memfd_create(name, flags)
    except OSError as error:
        assert error.errno == 22
    else:
        raise RuntimeError("memfd_create accepted invalid arguments")
fd = os.memfd_create("session", 1)
assert not os.get_inheritable(fd)
os.ftruncate(fd, 0)
assert os.fstat(fd).st_size == 0
assert os.write(fd, b"abcdef") == 6
assert os.lseek(fd, 0, 0) == 0
other = os.dup(fd)
assert os.read(other, 3) == b"abc"
os.close(other)
assert os.read(fd, 3) == b"def"
os.close(fd)
print("memfd ready", flush=True)'
nnn -V
/usr/bin/quickshell --version
output=$(/usr/bin/quickshell --help)
case "$output" in *shell.qml*ipc*|*ipc*shell.qml*) echo 'help ready';; *) exit 9;; esac
if /usr/bin/quickshell --linxnu-invalid 2>/tmp/error; then exit 10; else code=$?; fi
case "$(cat /tmp/error)" in *--linxnu-invalid*--help*) echo invalid=$code;; *) exit 11;; esac
"""
VERSION = (b"GNU bashbug, version 5.3.20-release\n/bin/bashbug status=2\n./bashbug status=2\nalias:two words\n"
           b"/usr\n.cpython-314-aarch64-linux-gnu.so\npydoc ready\n"
           b'{"norm2": 30.0, "mean": 2.5}\n'
           b"memfd ready\n5.3\nQuickshell 0.3.2 (revision , distributed by Arch Linux)\nhelp ready\ninvalid=109\n")
DENIED = {
    "bashbug": ("bin/bashbug",),
    "pydoc3.14": ("bin/pydoc3.14", "bin/python3.14", "lib/python3.14/pydoc.py"),
    "python3.14-config": ("bin/python3.14-config",),
    "python3.14": ("lib/python3.14/enum.py", *(str(p.relative_to("usr")) for p in PYTHON_EXTENSIONS)),
    "niri": ("bin/niri", "lib/libinput.so.10"),
    "nnn": ("bin/nnn",),
    "quickshell": ("bin/quickshell", "lib/libproxy/libpxbackend-1.0.so"),
    "wayland-info": ("bin/wayland-info",),
    "weston-simple-shm": ("bin/weston-simple-shm",),
    "weston-simple-egl": ("bin/weston-simple-egl", "lib/libGLESv2.so.2"),
    "weston-image": ("bin/weston-image", "lib/libjpeg.so.8", "lib/libwebp.so.7", "share/weston/icon_window.png"),
    "foot": ("bin/foot", "lib/libfcft.so.4", "lib/libutf8proc.so.3"),
    "mg": ("bin/mg", "lib/libbsd.so.0", "lib/libmd.so.0"),
    "ls": ("lib/libcap.so.2",),
}


def script_leaf(image, data):
    unit = 16384
    superblock = image[65536:65536 + 4096]
    require(superblock[64:72] == b"_BHRfS_M" and struct.unpack_from("<II", superblock, 144) == (unit, unit) and
            changed(superblock, 48, 65536) == superblock, "Expected the generated Btrfs volume")
    seen = set()

    def items(owner, generation, start, level):
        require(start not in seen and start % unit == 0 and 0 < start <= len(image) - unit and level < 8,
                "Invalid Btrfs tree pointer")
        seen.add(start)
        block = image[start:start + unit]
        require(block[32:48] == superblock[32:48] and changed(block, 48, start) == block and
                struct.unpack_from("<QQ", block, 80) == (generation, owner) and block[100] == level,
                "Expected a valid directly mapped Btrfs tree block")
        count, = struct.unpack_from("<I", block, 96)
        width = 33 if level else 25
        require(count <= (unit - 101) // width, "Invalid Btrfs item count")
        for i in range(count):
            key = 101 + i * width
            if level:
                child, version = struct.unpack_from("<QQ", block, key + 17)
                yield from items(owner, version, child, level - 1)
            else:
                offset, length = struct.unpack_from("<II", block, key + 17)
                require(count * width <= offset <= unit - 101 - length, "Invalid Btrfs item bounds")
                yield struct.unpack_from("<QBQ", block, key), start, 101 + offset, length

    generation, root = struct.unpack_from("<QQ", superblock, 72)
    matches = []
    for key, block, pos, size in items(1, generation, root, superblock[198]):
        if key != (256, 132, 0):
            continue
        require(size >= 239, "Short Btrfs subvolume item")
        version, _, tree = struct.unpack_from("<QQQ", image, block + pos + 160)
        for (_, kind, offset), start, at, length in items(256, version, tree, image[block + pos + 238]):
            if kind == 108 and not offset and length == 21 + len(data):
                item = start + at
                if image[item + 21:item + length] == data:
                    require(struct.unpack_from("<Q5s", image, item + 8) == (len(data), bytes(5)),
                            "Expected an uncompressed inline Btrfs extent")
                    matches.append((start, at + 21))
    require(len(matches) == 1, "Expected one live inline script")
    return matches[0]


def change_small_file(path, data):
    require(len(data) > 64 and data.startswith((b"#!", b"\x89PNG")), "Expected an installed script or window icon")
    index = min(len(data) - 1, 1023)
    with path.open("r+b") as f, mmap.mmap(f.fileno(), 0) as image:
        if image[1080:1082] == b"\x53\xef":
            offset = image.find(data)
            require(offset >= 0 and not offset % 4096 and image.find(data, offset + 1) < 0,
                    "Expected one installed ext4 file")
            image[offset + index] ^= 1
            return
        start, pos = script_leaf(image, data)
        leaf = image[start:start + 16384]
        pos += index
        image[start:start + 16384] = changed(leaf, pos, leaf[pos] ^ 1, 1)


def check_script_copy(path, clients):
    files = {p: (None, body) for p, body in clients.items()
             if p.parent == Path("usr/bin") and body.startswith(b"#!")}
    data = files[Path("usr/bin/bashbug")][1]
    with path.open("r+b") as f, mmap.mmap(f.fileno(), 0) as image:
        start, pos = script_leaf(image, data)
        leaf = image[start:start + 16384]
        require(not any(image[16384:32768]), "Expected empty reserved test space")
        stale = changed(changed(leaf, 48, 16384), pos - 21, 1)
        image[16384:32768] = stale
        entries = inline_programs(path, files)
        dictionary = set(chunks(files, entries))
        for base in (start, 16384):
            for i in range(pos - pos % BLOCK, pos + len(data), BLOCK):
                require(image[base + i:base + i + BLOCK] in dictionary, "Script leaked into literal blocks")
        change_small_file(path, data)
        require(image[16384:32768] == stale and image[start + pos + 1023] == data[1023] ^ 1,
                "Changed the wrong Btrfs script copy")
        image[16384:32768] = bytes(16384)


def test(command):
    clients = applications(offline=True)
    clients.update({name: data for name, (_, data) in shell_files(True).items() if data})
    clients.update({name: data for name, (_, data) in python_files(True, extensions=True).items() if data})
    python = Path("usr/bin/python3.14")
    clients[python] = load(ROOT / python, ELFS[python]).data
    with tempfile.TemporaryDirectory() as folder:
        cwd = Path(folder) / "work"
        cwd.mkdir()
        disk = Path(folder) / "changed.img"
        for kind in ("ext4", "btrfs-16"):
            image = BASE / (kind + ".img")
            size = (512 if kind == "btrfs-16" else 256) << 20
            full = session(command, cwd, image, ADDITIONAL + SCRIPT, VERSION + EXPECTED, 1, size)
            shell = session(command, cwd, image, b"test ! -e /tmp/error && " + FRESH, b"fresh\n", 0, size)
            if full < shell + 170000000:
                raise SystemExit("Desktop dependencies were not read on demand")
            print(f"PASS {kind} Bash, installed shell script, Python, memfd, Quickshell and Niri validation, {full} bytes read")
            for program, files in DENIED.items():
                script = b"echo ready\n/usr/bin/" + program.encode() + b" --version\n"
                for name in files:
                    shutil.copyfile(image, disk)
                    data = clients.get(Path("usr", name))
                    if program == "bashbug" and kind == "btrfs-16":
                        check_script_copy(disk, clients)
                    elif data and data.startswith((b"#!", b"\x89PNG")):
                        change_small_file(disk, data)
                    else:
                        change(disk, name, data)
                    session(command, cwd, disk, script, b"ready\n", 126, size)
            print(f"PASS {kind} altered desktop programs and dependencies refused")


if __name__ == "__main__":
    if not sys.argv[1:]:
        raise SystemExit("Missing desktop root command")
    test([str(Path(a).absolute()) if Path(a).exists() else a for a in sys.argv[1:]])
