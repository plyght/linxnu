import argparse
import json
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

INDEX = "43b989ffdb9fc94f6f26a4ccbb6f6c6c354f9a5a301307e9aed00bb0fd33bd37"
GEOMETRY = ("usr/share/xkeyboard-config-2/geometry/pc", "pc",
            "76a8d3c15451770719f5ad6b817ac18cb1496ecde9b165763af2ba57cda55336")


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
                include_elf(files, path, (work / path).read_bytes())
        path = Path("usr/share/X11/xkb/geometry/pc")
        entry = tarfile.TarInfo(str(path))
        entry.mode = 0o644
        files[path] = entry, (work / GEOMETRY[0]).read_bytes()
    return files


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
    size = 2 * BYTES
    if args.create:
        make_image("ext4", files, image, image_size=size)
        describe(image, files, image_size=size)
    materialize(image, files, image_size=size)
    print("Verified signed Xwayland, xkbcomp, xeyes and xsetroot in the Linux test installation")


if __name__ == "__main__":
    main()
