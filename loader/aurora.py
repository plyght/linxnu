import json
import os
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import assets
import catalog
import pond
import qt
import qt_egl
import root_ui
from desktop_packages import PROFILES, desktop_packages, require
from fetch import checked
from usr_files import measure

RESOURCES = Path(__file__).with_name("desktop_resources.json")
PIN = "df6302f88eb39a45e7933a77ddacc176367f86cc9cb003bdf0386b72787334ca"
SHELL = {Path("usr/bin/bash"), Path("usr/lib/libreadline.so.8"), Path("usr/lib/libncursesw.so.6")}


def requirements():
    resources = json.loads(checked(RESOURCES.read_bytes(), PIN, "desktop resources"))
    extra = {Path(name): digest for name, digest in resources.items() if name not in assets.RESOURCES[assets.FONTS]}
    extra.update({path: catalog.ELFS[path] for path in SHELL})
    extra.update({Path(qt.CTYPE): qt.CTYPE_DIGEST, pond.CORE_INDEX: pond.CORE_DIGEST})
    extra.update(qt_egl.MODULES)
    extra.update(qt_egl.QMLDIRS)
    links = root_ui.library_links()
    for _, _, *members in catalog.PACKAGES.values():
        for member, name, _ in members:
            target = Path(member)
            path = target.with_name(name)
            if path in SHELL and target != path:
                links[path] = target
    for path in extra:
        if path.is_relative_to(assets.XKB_LINK):
            links[path] = assets.XKB_TARGET / path.relative_to(assets.XKB_LINK)
    profiles = {}
    for name in PROFILES:
        _, files, aliases = desktop_packages(name)
        require(files.keys().isdisjoint(extra) and len(extra) == 70, "Unexpected desktop input set")
        hashes = {path: digest for path, (_, digest) in files.items()} | extra
        targets = aliases | links
        profiles[name] = {p: (digest, targets.get(p)) for p, digest in hashes.items()}
    return profiles


def compare(root_fd):
    profiles = requirements()
    results = {name: {"Missing": [], "Different": [], "Could not verify": []} for name in profiles}
    paths = sorted(profiles["arch"])
    for path in paths:
        targets = {spec[path][1] for spec in profiles.values()} - {None}
        try:
            observed = measure(root_fd, path, targets)
        except ValueError:
            for failures in results.values():
                failures["Could not verify"].append(path)
            continue
        for name, spec in profiles.items():
            digest, target = spec[path]
            if observed is None:
                results[name]["Missing"].append(path)
            elif observed[1] != digest or observed[2] not in (path, target):
                results[name]["Different"].append(path)
    return len(paths), results


def report(total, results):
    mismatches = {name: sum(map(len, groups.values())) for name, groups in results.items()}
    best = min(mismatches.values())
    closest = [name for name, count in mismatches.items() if count == best]
    if not best:
        require(len(closest) == 1, "Ambiguous desktop build")
        return 0, [f"All {total} Bash and graphical desktop files match LINXNU_DESKTOP_PACKAGES={closest[0]}.",
                   "The Mac still needs to verify partition access, the account and the full session."]
    lines = ["No complete desktop match. Leave the installed packages unchanged."]
    lines.append(f"{', '.join(closest)} matched {total - best} of {total} files.")
    for reason in results[closest[0]]:
        paths = sorted({path for name in closest for path in results[name][reason]})
        if paths:
            sample = ", ".join("/" + str(path) for path in paths[:6])
            lines.append(f"{reason} ({len(paths)})  {sample}" + (" ..." if len(paths) > 6 else ""))
    return 1, lines


def layout(data):
    unknown = "Storage layout unconfirmed. Leave the partition untouched."
    if len(data) > 1 << 20 or not data.endswith(b"\n"):
        return False, unknown
    volumes = {}
    for line in data.splitlines():
        before, _, after = line.partition(b" - ")
        fields, volume = before.split(), after.split()
        if len(fields) < 6 or len(volume) < 3:
            return False, unknown
        point = fields[4]
        if point in (b"/", b"/home"):
            if point in volumes:
                return False, unknown
            volumes[point] = fields[3], volume[0], volume[1]
        if point in (b"/usr", b"/etc") or point.startswith((b"/usr/", b"/home/", b"/etc/")):
            return False, "Additional mounts may hide files from the partition reader."
    if b"/" not in volumes:
        return False, unknown
    base, kind, device = volumes[b"/"]
    if device.startswith((b"/dev/mapper/", b"/dev/dm-")):
        return False, "Linux uses a mapped root device. The reader cannot open encrypted or layered volumes."
    if not re.fullmatch(rb"/dev/nvme[0-9]+n[0-9]+p[0-9]+", device) or kind not in (b"ext4", b"btrfs"):
        return False, unknown
    if b"/home" in volumes:
        sibling = {b"/root": b"/home", b"/@": b"/@home"}.get(base)
        if sibling and kind == b"btrfs" and volumes[b"/home"] == (sibling, kind, device):
            return True, "Linux reports Btrfs root and home subvolumes on one NVMe partition."
        return False, "The separate home mount needs review before partition access."
    return True, f"Linux reports {kind.decode()} on an NVMe partition without a separate home mount."


def main():
    if sys.argv[1:] or sys.platform != "linux" or os.uname().machine != "aarch64":
        print("Run python3 -ISB loader/aurora.py on ARM64 Linux.", file=sys.stderr)
        return 2
    if os.getuid() != os.geteuid() or os.getgid() != os.getegid() or not os.geteuid():
        print("Use your regular Linux account without sudo.", file=sys.stderr)
        return 2
    try:
        with open("/proc/self/mountinfo", "rb") as source:
            recognized, description = layout(source.read((1 << 20) + 1))
        root = os.open("/", os.O_PATH | os.O_DIRECTORY)
        try:
            status, lines = report(*compare(root))
        finally:
            os.close(root)
    except (OSError, ValueError):
        print("Could not finish the package comparison. No result accepted.", file=sys.stderr)
        return 2
    print(description, *lines, sep="\n")
    return status or int(not recognized)


if __name__ == "__main__":
    raise SystemExit(main())
