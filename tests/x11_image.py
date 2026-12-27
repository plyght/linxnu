import argparse
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from assets import PINS, XKB
from catalog import PACKAGES
from compose import include_elf, root_files
from elf import require
from fetch import KEYRING, checked, fetch
from roots import BASE, BYTES, describe, make_image, materialize

INDEX = "e2c01dee6a93d9ee29d0f37bdec16d49221adb5ba0e5ff893d8712445f04f4b3"
GEOMETRY = ("usr/share/xkeyboard-config-2/geometry/pc", "pc",
            "76a8d3c15451770719f5ad6b817ac18cb1496ecde9b165763af2ba57cda55336")
HOME = Path("home/linxnu")
NOTE = HOME / "notes.txt"
LAUNCHER = Path("usr/share/applications/xeyes.desktop")
SIZE = 4 * BYTES


def include_data(files, path, data):
    require(path not in files, "duplicate X11 fixture file " + str(path))
    entry = tarfile.TarInfo(str(path))
    entry.mode = 0o644
    entry.size = len(data)
    files[path] = entry, data


def linux_files(source):
    files = root_files("desktop", source)
    data = Path(__file__).with_name("x11_files.json").read_bytes()
    inputs = json.loads(checked(data, INDEX, "X11 test installation"))
    with tempfile.TemporaryDirectory(dir=BASE) as folder:
        work = Path(folder)
        fetch({KEYRING: PACKAGES[KEYRING], XKB: (*PINS[XKB][1:], GEOMETRY), **inputs}, work)
        for package in inputs.values():
            for member, name, _ in package[2:]:
                path = Path(member).parent / name
                data = (work / path).read_bytes()
                if path.parent in (Path("usr/bin"), Path("usr/lib")):
                    include_elf(files, path, data)
                else:
                    include_data(files, path, data)
        include_data(files, Path("usr/share/X11/xkb/geometry/pc"), (work / GEOMETRY[0]).read_bytes())
    files[HOME][0].mode = 0o700
    include_data(files, NOTE, b"Afternoon notes\n")
    include_data(files, LAUNCHER,
                 b"[Desktop Entry]\nType=Application\nName=Eyes\nExec=xeyes\nTerminal=false\n")
    return files


def create_recipe(recipe, files):
    with tempfile.TemporaryDirectory(dir=recipe.parent) as folder:
        image = Path(folder, "x11.img")
        make_image("ext4", files, image, image_size=SIZE)
        commands = []
        for path in (*reversed(LAUNCHER.parents[:-1]), LAUNCHER):
            commands.extend((f"set_inode_field /{path} uid 0", f"set_inode_field /{path} gid 0"))
        for path in (HOME, NOTE):
            commands.extend((f"set_inode_field /{path} uid 1100", f"set_inode_field /{path} gid 1101",
                             f"stat /{path}"))
        result = subprocess.run(["debugfs", "-w", "-f", "-", image], input="\n".join(commands) + "\n",
                                text=True, capture_output=True, check=True, timeout=30)
        require(len(re.findall(r"^User:\s+1100\s+Group:\s+1101\b", result.stdout, re.M)) == 2,
                "Linux account does not own its X11 test home and document")
        subprocess.run(["e2fsck", "-fn", image], check=True, timeout=90)
        describe(image, files, image_size=SIZE)
        image.with_suffix(".json").replace(recipe)


def main():
    parser = argparse.ArgumentParser(description="Verify an Arch installation with Xwayland and X11 clients")
    parser.add_argument("--create", action="store_true")
    parser.add_argument("--pond", required=True)
    args = parser.parse_args()
    image = Path("build/desktop-roots/x11.img")
    recipe = image.with_suffix(".json")
    for path in (*image.parents, image, recipe):
        require(not path.is_symlink(), "redirected X11 test path")
    for path in (image, recipe):
        require(not path.exists() or path.is_file(), "expected a regular X11 test file")
    image.parent.mkdir(parents=True, exist_ok=True)
    files = linux_files(args.pond)
    if args.create:
        create_recipe(recipe, files)
    materialize(image, files, image_size=SIZE)
    print("Verified signed Xwayland, xkbcomp, xeyes, xsetroot, xedit, xwininfo and xsel in the Linux test installation")


if __name__ == "__main__":
    main()
