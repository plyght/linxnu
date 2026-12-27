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
from desktop_packages import BASE_LIBS, BASE_PROFILES, PROFILES, desktop_packages, require
from fetch import checked
from usr_files import entry, measure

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
    return compare_profiles(requirements(), lambda path, targets: measure(root_fd, path, targets))


def compare_profiles(profiles, lookup):
    results = {name: {"Missing": [], "Different": [], "Could not verify": []} for name in profiles}
    paths = sorted(profiles["arch"])
    for path in paths:
        targets = {spec[path][1] for spec in profiles.values()} - {None}
        try:
            observed = lookup(path, targets)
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


def package_builds(profile):
    def label(key):
        return Path(key).name.rsplit("-", 1)[0]

    packages, _, _ = desktop_packages(profile)
    builds = {Path(path): label(key) for key, spec in packages.items() for path in spec["members"]}
    if profile in BASE_PROFILES:
        builds.update(dict.fromkeys(BASE_LIBS, "systemd-libs-262"))
    for key, (_, _, *members) in catalog.PACKAGES.items():
        for member, name, _ in members:
            path = Path(member).with_name(name)
            if path in SHELL:
                builds[path] = label(key)
    for key in (assets.XKB, assets.X11):
        for path in map(Path, assets.RESOURCES[key]):
            if path.is_relative_to(assets.XKB_TARGET):
                path = assets.XKB_LINK / path.relative_to(assets.XKB_TARGET)
            builds[path] = label(key)
    builds[Path(qt.CTYPE)] = label(qt.GLIBC)
    builds[root_ui.winit.WINDOW] = label(root_ui.winit.PACKAGE)
    builds.update(dict.fromkeys((*qt.ELFS, qt_egl.PLUGIN), label(qt.PACKAGE)))
    qml = (*pond.ELFS, pond.CORE_INDEX, *qt_egl.QMLDIRS, *qt_egl.CONTROLS)
    builds.update(dict.fromkeys(qml, label(pond.PACKAGE)))
    return builds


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
    affected = set()
    for name in closest:
        builds = package_builds(name)
        affected.update(builds[path] for paths in results[name].values() for path in paths)
    lines.append("This build expects " + ", ".join(sorted(affected)) + ".")
    for reason in results[closest[0]]:
        paths = sorted({path for name in closest for path in results[name][reason]})
        if paths:
            sample = ", ".join("/" + str(path) for path in paths[:6])
            lines.append(f"{reason} ({len(paths)})  {sample}" + (" ..." if len(paths) > 6 else ""))
    return 1, lines


def read_fstab(root_fd):
    path = Path("etc/fstab")
    with entry(root_fd, path, ()) as opened:
        if opened is None:
            return None
        fd, _, before = opened
        if not 0 < before[2] <= 16384:
            return None
        with open(f"/proc/self/fd/{fd}", "rb", buffering=0) as source:
            data = source.read(16385)
        with entry(root_fd, path, ()) as current:
            if len(data) == before[2] and current and current[2] == before:
                return data
    return None


def btrfs_options(raw):
    parts = raw.split(b",")
    values = {part.partition(b"=")[0]: part for part in parts}
    require(len(values) == len(parts) and b"" not in values, "Ambiguous Btrfs options")
    return values


def split_matches(data, volumes):
    if not data or any(c in data for c in (b"\0", b"\v", b"\f")):
        return False
    rows = {}
    for line in data.split(b"\n"):
        fields = re.split(rb"(?:^|[ \t\r])#", line, maxsplit=1)[0].split()
        if fields:
            if len(fields) != 6 or fields[1] in rows:
                return False
            rows[fields[1]] = fields
    if b"/" not in rows or b"/home" not in rows:
        return False
    device = rows[b"/"][0]
    if not re.fullmatch(rb"UUID=[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", device):
        return False
    modes, ids = set(), set()
    for source, point, kind, raw, dump, check in rows.values():
        if point in (b"/boot", b"/boot/efi", b"/efi"):
            if source == device or not (kind == b"vfat" or (point == b"/boot" and kind == b"ext4")):
                return False
            continue
        if point not in volumes or (source, kind, dump, check) != (device, b"btrfs", b"0", b"0"):
            return False
        name, _, _, mounted = volumes[point]
        live, flags = btrfs_options(mounted), btrfs_options(raw)
        if b"subvol" in live and live[b"subvol"] != b"subvol=" + name:
            return False
        identity = live.get(b"subvolid")
        if identity:
            number = re.fullmatch(rb"subvolid=([1-9][0-9]{2,19})", identity)
            if identity in ids or not number or not 256 <= int(number[1]) < 1 << 64:
                return False
            ids.add(identity)
        if flags.pop(b"subvol", None) not in (b"subvol=" + name, b"subvol=" + name[1:]):
            return False
        compression = flags.pop(b"compress", None)
        if name.startswith(b"/@"):
            if compression not in (None, b"compress=zstd", b"compress=zstd:1", b"compress=zstd:3"):
                return False
            if flags:
                allowed = {b"rw", b"relatime", b"noatime", b"ssd", b"discard=async", b"space_cache=v2", identity}
                if (flags.get(b"rw") != b"rw" or not allowed.issuperset(flags.values())
                        or (b"noatime" in flags and b"relatime" in flags)):
                    return False
        elif flags or compression != b"compress=zstd:1":
            return False
        modes.add((bool(flags), b"compress=zstd:3" if compression == b"compress=zstd" else compression))
    return len(modes) == 1


def layout(data, root_fd=None):
    unknown = "Storage layout unconfirmed. Leave the partition untouched."
    if len(data) > 1 << 20 or b"\0" in data or not data.endswith(b"\n"):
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
            volumes[point] = fields[3], volume[0], volume[1], volume[2]
        if point in (b"/usr", b"/etc") or point.startswith((b"/usr/", b"/home/", b"/etc/")):
            return False, "Additional mounts may hide files from the partition reader."
    if b"/" not in volumes:
        return False, unknown
    base, kind, device, _ = volumes[b"/"]
    if device.startswith((b"/dev/mapper/", b"/dev/dm-")):
        return False, "Linux uses a mapped root device. The reader cannot open encrypted or layered volumes."
    if not re.fullmatch(rb"/dev/nvme[0-9]+n[0-9]+p[0-9]+", device) or kind not in (b"ext4", b"btrfs"):
        return False, unknown
    if b"/home" in volumes:
        sibling = {b"/root": b"/home", b"/@": b"/@home"}.get(base)
        if sibling and kind == b"btrfs" and volumes[b"/home"][:3] == (sibling, kind, device):
            try:
                if root_fd is not None and split_matches(read_fstab(root_fd), volumes):
                    return True, "Linux reports matching Btrfs root and home entries on one NVMe partition."
            except (OSError, ValueError):
                pass
            return False, "Could not confirm the Btrfs root and home entries in fstab. Leave the partition untouched."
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
            mountinfo = source.read((1 << 20) + 1)
        root = os.open("/", os.O_PATH | os.O_DIRECTORY)
        try:
            recognized, description = layout(mountinfo, root)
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
