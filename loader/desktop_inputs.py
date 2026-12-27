import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import aurora
from desktop_packages import PROFILES, require


def graphics():
    profiles = aurora.requirements()
    for spec in profiles.values():
        for path in aurora.SHELL:
            del spec[path]
    require(len(PROFILES) == 3 and len(profiles["arch"]) == 184 and
            all(spec.keys() == profiles["arch"].keys() for spec in profiles.values()),
            "Unexpected graphics profile paths")
    return profiles


def table():
    profiles = graphics()
    print("const char *const lx_graphics[][4] = {")
    for path in sorted(profiles["arch"]):
        entries = [path, *(profiles[name][path][1] for name in PROFILES)]
        for entry in filter(None, entries):
            require(re.fullmatch(r"usr/(bin|lib|share)/[A-Za-z0-9_.+/-]+", str(entry)) and
                    ".." not in entry.parts and len(str(entry)) < 95, "Invalid graphics input path")
        print("    {" + ", ".join(json.dumps("/" + str(p)) if p else "0" for p in entries) + "},")
    print("};")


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
        elif status <= len(PROFILES):
            target = profiles[PROFILES[status - 1]][path][1] if status else path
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
