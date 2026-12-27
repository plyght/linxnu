import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import aurora
import pond
from desktop_packages import require

LINK_PROFILES = ("arch", "aurora", "aurora-262")


def graphics():
    profiles = aurora.requirements()
    for spec in profiles.values():
        for path in aurora.SHELL:
            del spec[path]
    require(len(LINK_PROFILES) == 3 and len(profiles["arch"]) == 184 and
            all(spec.keys() == profiles["arch"].keys() for spec in profiles.values()),
            "Unexpected graphics profile paths")
    for path in profiles["arch"]:
        targets = {profiles[name][path][1] for name in LINK_PROFILES}
        require(all(spec[path][1] in targets for spec in profiles.values()), "Unrepresented graphics package link")
    return profiles


def table():
    profiles = graphics()
    print("const char *const lx_graphics[][4] = {")
    for path in sorted(profiles["arch"]):
        entries = [path, *(profiles[name][path][1] for name in LINK_PROFILES)]
        for entry in filter(None, entries):
            require(re.fullmatch(r"usr/(bin|lib|share)/[A-Za-z0-9_.+/-]+", str(entry)) and
                    ".." not in entry.parts and len(str(entry)) < 95, "Invalid graphics input path")
        print("    {" + ", ".join(json.dumps("/" + str(p)) if p else "0" for p in entries) + "},")
    print("};")
    require(len(pond.SHELL_FILES) == 40, "Unexpected Pond file count")
    print("const char *const lx_pond[] = {")
    for name in pond.SHELL_FILES:
        path = name.removeprefix("shell/")
        require(re.fullmatch(r"[A-Za-z0-9_.+/-]+", path) and len(path) < 96 and
                all(part and not part.startswith(".") for part in path.split("/")), "Invalid Pond input path")
        print("    " + json.dumps(path) + ",")
    print("};")


def read_pond(files):
    from installed import ReaderError, receive

    size = files.request(b"/usr/share/pond-interface/shell")
    if size in (0, -13):
        return None
    if not 0 < size <= 192 << 10:
        raise ReaderError("Invalid Pond component list size")
    data = receive(files.sock, size)
    records = {}
    pos = 0
    for name in pond.SHELL_FILES:
        length = int.from_bytes(data[pos:pos + 2], "little")
        pos += 2
        if not 0 < length <= 48 << 10 or pos + length > size:
            raise ReaderError("Invalid Pond component size")
        records[name] = data[pos:pos + length]
        pos += length
    if pos != size:
        raise ReaderError("Unexpected extra Pond components")
    try:
        return pond.installed_shell(records)
    except ValueError:
        return None


def compare(files):
    from installed import ReaderError, receive

    profiles = graphics()
    paths = sorted(profiles["arch"])
    size = files.request(b"/usr/share/linxnu-graphics")
    if size != 33 * len(paths):
        raise ReaderError("Invalid graphics fingerprint count")
    data = receive(files.sock, size)
    observations = {}
    for index, path in enumerate(paths):
        offset = index * 33
        status = data[offset]
        if status == 4:
            observations[path] = None
        elif status == 5:
            continue
        elif status <= len(LINK_PROFILES):
            target = profiles[LINK_PROFILES[status - 1]][path][1] if status else path
            if target is None:
                raise ReaderError("Invalid graphics package link")
            observations[path] = None, data[offset + 1:offset + 33].hex(), target
        else:
            raise ReaderError("Invalid graphics fingerprint status")

    def lookup(path, _):
        require(path in observations, "Cannot read graphics file")
        return observations[path]

    return aurora.compare_profiles(profiles, lookup)


if __name__ == "__main__":
    table()
