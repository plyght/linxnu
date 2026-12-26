import json
import sys
from pathlib import Path

import desktop
import plan
from desktop_packages import CACHE, DESKTOP, ELFS, ROOT, regular
from elf import Elf, load, require, resolve
from fetch import checked, members

PROGRAMS = {"dbus-daemon": "dbus", "dbus-send": "dbus", "gdbus": "glib2"}


def executable(name):
    require(name in PROGRAMS, "unsupported session bus program")
    package, = (key for key in DESKTOP if key.startswith(f"core/{PROGRAMS[name]}-"))
    spec = DESKTOP[package]
    data = regular(CACHE / Path(package).name, spec["size"], spec["sha256"])
    path = "usr/bin/" + name
    return Elf(name, members(data, [path])[path])


def build(name, linux):
    entry = Path("usr/bin", name)
    main = executable(name)
    index = json.loads(checked(desktop.INDEX_PATH.read_bytes(), desktop.INDEX, "desktop operand index"))
    index[name] = plan.annotations(main)
    images = resolve(entry, ELFS.keys() | {entry},
                     lambda path: main if path == entry else load(ROOT / path, ELFS[path], ROOT, ELFS))
    objects = [desktop.ThreadImage(image, number, linux, index[image.name]) for number, image in enumerate(images)]
    with Path("build", name + ".s").open("w") as out:
        plan.emit(objects, linux, out)
    print(f"{name} uses {len(objects)} verified ARM64 files")
    if linux:
        print(" ".join(f"-Wl,--defsym,{o.delta}={o.data}-{o.text}" for o in objects))


if __name__ == "__main__":
    require(len(sys.argv) in (2, 3) and sys.argv[2:] in ([], ["--linux"]), "invalid arguments")
    build(sys.argv[1], "--linux" in sys.argv)
