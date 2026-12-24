import json
import sys
import tempfile
from pathlib import Path

import desktop
import fetch
import plan
from catalog import ELFS, PACKAGES, ROOT
from elf import MAX_IMAGES, MAX_PLAN, PAGE, closure, dependency, load, require

INDEX = "85ab21534bd5d1b00f3674d5e8356d4791b81aff3f3f5c4ff20403e2f898adde"
INDEX_PATH = Path("build/module-index.json")
FOLDER = Path("build/modules")
PLUGINS = json.loads(Path(__file__).with_suffix(".json").read_bytes())
FILES = {Path(src): sha for pkg in PLUGINS.values() for src, name, sha in pkg[2:]}


def packages():
    fetch.fetch({fetch.KEYRING: PACKAGES[fetch.KEYRING], **PLUGINS}, FOLDER)


def index_bytes():
    with tempfile.TemporaryDirectory(dir=FOLDER.parent) as tmp:
        file = Path(tmp, "verified.elf")
        index = {p.name: plan.annotations(load(FOLDER / p, digest, FOLDER, FILES), file)
                 for p, digest in FILES.items()}
    encoded = (json.dumps(index, sort_keys=True, separators=(",", ":")) + "\n").encode()
    plan.distro.digest(encoded, INDEX, "module operand index")
    return encoded


def extend(images, entries, roots):
    catalog = {}
    sources = {}
    for root, files in roots:
        for path, digest in files.items():
            require(path not in catalog, "duplicate module path")
            catalog[path] = digest
            sources[path] = (root, files)
    names = {e.name: e for e in images}
    paths = [""] * len(images)
    pending = list(entries)
    for path in pending:
        require(path in catalog and path.parts[:2] == ("usr", "lib"), "unapproved module path")
        if path.name in names:
            require(path == Path("usr/lib", path.name) or "/" + str(path) in paths, "ambiguous module")
            continue
        root, files = sources[path]
        image = load(root / path, catalog[path], root, files)
        require(not image.interp and (image.soname == path.name or
                (path in entries and not image.soname)), "unexpected module identity")
        require(len(images) < MAX_IMAGES, "too many modules")
        names[path.name] = image
        images.append(image)
        paths.append("/" + str(path))
        pending.extend(dependency(image, path.parent, name, catalog) for name in image.needed)
    require(sum(((e.rx[5] + PAGE - 1) & -PAGE) + ((e.end - e.base + PAGE - 1) & -PAGE)
                for e in images) <= MAX_PLAN, "module plan too large")
    return paths


def build(linux):
    index = {}
    for path, digest in ((plan.INDEX_PATH, plan.INDEX), (INDEX_PATH, INDEX)):
        encoded = path.read_bytes()
        plan.distro.digest(encoded, digest, "operand index")
        index.update(json.loads(encoded))
    images = closure("lua")
    paths = extend(images, [*FILES, Path("usr/lib/libmpfr.so.6")], [(ROOT, ELFS), (FOLDER, FILES)])
    folder = Path("build/objects-modules")
    folder.mkdir(exist_ok=True)
    objects = [desktop.DesktopImage(e, i, linux, index[e.name], folder) for i, e in enumerate(images)]
    with Path("build/modules.s").open("w") as out:
        plan.emit(objects, linux, out, adjacent=True)
        plan.emit_paths(paths, out)
    if linux:
        print(" ".join(f"-Wl,--defsym,{o.delta}={o.data}-{o.text}" for o in objects))


if __name__ == "__main__":
    if sys.argv[1:] == ["--index"]:
        INDEX_PATH.write_bytes(index_bytes())
    elif sys.argv[1:] == ["--fetch"]:
        packages()
    else:
        require(sys.argv[1:] in ([], ["--linux"]), "invalid arguments")
        build("--linux" in sys.argv)
