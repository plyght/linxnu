import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from desktop_packages import ELFS, IMAGE_COUNTS
from elf import Elf, dependency, require
from fetch import checked
from qt_egl import ARCHIVE, LIBRARIES, MODULES, PLUGINS, QMLDIRS


def rejected(action):
    try:
        action()
    except ValueError:
        return
    raise ValueError("Accepted an invalid Qt plugin location")


def main():
    catalog = ELFS | LIBRARIES
    data = ARCHIVE.read_bytes()
    table = ARCHIVE.with_suffix(".s").read_text().split("_lx_qt_offsets:\n")[1]
    offsets = [int(row.removeprefix(".quad ")) for row in table.splitlines()]
    count = IMAGE_COUNTS["quickshell"]
    require(len(offsets) == count + len(MODULES) and not any(offsets[:count]), "Invalid Qt metadata table")
    for path, offset in zip(MODULES, offsets[count:]):
        if path not in PLUGINS:
            require(not offset, "Unexpected Qt plugin metadata")
            continue
        name = ("/" + str(path)).encode() + b"\0"
        require(offset >= len(name) + 4 and data[offset - len(name):offset] == name, "Wrong Qt plugin path")
        end = offset - len(name)
        length = int.from_bytes(data[end - 4:end], "little")
        binary = checked(data[offset:offset + length], PLUGINS[path], path.name)
        plugin = Elf(path.name, binary)
        library = plugin.needed[0]
        require(dependency(plugin, path.parent, library, catalog) == Path("usr/lib", library),
                "Wrong plugin dependency")
        rejected(lambda: dependency(plugin, path.parent.parent, library, catalog))
        runpath = plugin.runpath[0].encode()
        rejected(lambda: Elf(path.name, binary.replace(runpath, runpath[:-3] + b"xxx")))
    for path, digest in QMLDIRS.items():
        name = ("/" + str(path)).encode() + b"\0"
        start = data.index(name)
        length = int.from_bytes(data[start - 4:start], "little")
        start += len(name)
        checked(data[start:start + length], digest, str(path))
    print("PASS Qt Quick module paths, metadata, dependency origins and read-only import descriptors")


if __name__ == "__main__":
    main()
