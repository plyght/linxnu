import plistlib
import re
import subprocess
import sys
from collections import Counter
from uuid import UUID


TYPES = {
    "0fc63daf-8483-4772-8e79-3d69d8477de4": "data",
    "linux filesystem": "data",
    "linux filesystem data": "data",
    "b921b045-1df0-41c3-af44-4c6f280d3fae": "ARM64 root",
    "linux arm64 root": "ARM64 root",
    "ca7d7ccb-63ed-4c53-861c-1742536059cc": "LUKS",
    "linux luks": "LUKS",
    "e6d6d379-f507-44c2-a23c-238f2a3df928": "LVM",
    "linux lvm": "LVM",
}


def records(parent, key):
    values = parent[key]
    if not isinstance(values, list) or not all(isinstance(item, dict) for item in values):
        raise ValueError
    return values


def content(record):
    value = record["Content"]
    if not isinstance(value, str) or not value.strip():
        raise ValueError
    return value.casefold().replace("_", " ").strip()


def summarize(raw):
    disks = records(plistlib.loads(raw), "AllDisksAndPartitions")
    counts = Counter()
    tables = 0
    for disk in disks:
        if content(disk) != "guid partition scheme":
            continue
        tables += 1
        for partition in records(disk, "Partitions"):
            kind = content(partition)
            if kind in TYPES:
                counts[TYPES[kind]] += 1
            elif kind == "linux" or kind.startswith("linux "):
                counts["other Linux"] += 1
    if not tables:
        return "No internal physical GPT reported."
    if not counts:
        return "No recognized Linux partition types on internal GPT."
    return "Internal GPT type counts: " + ", ".join(
        f"{name}={counts[name]}" for name in sorted(counts)
    )


def require(condition):
    if not condition:
        raise ValueError


def partition_id(value):
    require(isinstance(value, str))
    parsed = UUID(value)
    require(parsed.int and str(parsed) == value.lower())
    return parsed


def positive(value):
    require(type(value) is int and 0 < value < 2**64)
    return value


def metadata(*arguments):
    result = subprocess.run(
        ["/usr/sbin/diskutil", *arguments], check=True, capture_output=True, timeout=15,
    )
    record = plistlib.loads(result.stdout)
    require(isinstance(record, dict))
    return record


def inspect_media(row, whole, seen):
    name = row["DeviceIdentifier"]
    pattern = r"disk(?:0|[1-9][0-9]*)" if whole is None else whole + r"s[1-9][0-9]*"
    require(isinstance(name, str) and re.fullmatch(pattern, name) and name not in seen)
    seen.add(name)
    info = metadata("info", "-plist", name)
    is_whole = whole is None
    require(info["DeviceIdentifier"] == name and info["WholeDisk"] is is_whole)
    require(info["Internal"] is True and content(info) == content(row))
    require(positive(info["Size"]) == positive(row["Size"]))
    for key in ("IOKitSize", "TotalSize"):
        if key in info:
            require(positive(info[key]) == info["Size"])
    require(row.get("Internal", True) is True and row.get("WholeDisk", is_whole) is is_whole)
    return info


def check_transport(parent, media):
    require("VirtualOrPhysical" in parent)
    kinds = [item.get("VirtualOrPhysical", "Physical") for item in media]
    require(all(kind in ("Physical", "Unknown") for kind in kinds))
    if "Unknown" not in kinds:
        return
    path = parent["DeviceTreePath"]
    require(isinstance(path, str) and re.fullmatch(
        r"IODeviceTree:/arm-io/ans@[0-9a-fA-F]{1,16}/iop-ans-nub/AppleANS(?:[0-9]+NVMe|3CGv2)Controller", path))
    require(parent["BusProtocol"] == "Apple Fabric" and parent["DeviceBlockSize"] == 4096)
    require(parent["SolidState"] is True and parent["Removable"] is False and parent["Ejectable"] is False)
    whole = parent["DeviceIdentifier"]
    for item in media:
        child = item["DeviceIdentifier"] != whole
        node = "/dev/" + item["DeviceIdentifier"]
        require(item.get("DeviceNode", node) == node and item.get("ParentWholeDisk", whole) == whole)
        require(item.get("PartitionMapPartition", child) is child)
        require(item.get("DeviceTreePath", path) == path and item.get("BusProtocol", "Apple Fabric") == "Apple Fabric")
        require(positive(item.get("DeviceBlockSize", 4096)) == 4096 and item.get("SolidState", True) is True)
        for key in ("Removable", "Ejectable", "RemovableMedia", "RemovableMediaOrExternalDevice", "SystemImage"):
            require(item.get(key, False) is False)


def check_target(row, info):
    kind = TYPES.get(content(info))
    require(kind in ("data", "ARM64 root") and info["MountPoint"] == "")
    for record in (row, info):
        require(record.get("MountPoint", "") == "" and record.get("Mounted", False) is False)
        require(not any(k.startswith(("APFS", "CoreStorage", "LUKS", "LVM")) for k in record))
        for key in ("Encrypted", "Encryption", "FileVault", "Locked", "Fusion", "RAIDMaster", "RAIDSlice"):
            require(record.get(key, False) is False)
        for key in ("FilesystemType", "FilesystemName", "FilesystemUserVisibleName", "VolumeKind"):
            require(record.get(key, "").casefold() in ("", "ext4", "btrfs"))
    return kind


def scan_partitions():
    disks = records(metadata("list", "-plist", "internal", "physical"), "AllDisksAndPartitions")
    names, ids = set(), set()
    discovered = []
    for disk in disks:
        if content(disk) != "guid partition scheme":
            continue
        parent = inspect_media(disk, None, names)
        media = [disk, parent]
        name, size = parent["DeviceIdentifier"], parent["Size"]
        block = positive(parent["DeviceBlockSize"])
        require(block in (512, 4096) and size % block == 0)
        ranges = []
        partitions = records(disk, "Partitions")
        require(len(partitions) <= 128)
        for part in partitions:
            info = inspect_media(part, name, names)
            media.extend((part, info))
            require(info["ParentWholeDisk"] == name and info["PartitionMapPartition"] is True)
            require(positive(info["DeviceBlockSize"]) == block)
            uid = partition_id(info["DiskUUID"])
            require(uid not in ids and partition_id(part["DiskUUID"]) == uid)
            ids.add(uid)
            start = positive(info["PartitionMapPartitionOffset"])
            length = info["Size"]
            require(start % block == length % block == 0)
            require(2 * block + 16384 <= start and start + length <= size - block - 16384)
            if "PartitionMapPartitionOffset" in part:
                require(positive(part["PartitionMapPartitionOffset"]) == start)
            ranges.append((start, start + length))
            discovered.append(((uid, name, info["DeviceIdentifier"], size, block, start, length), part, info))
        check_transport(parent, media)
        ranges.sort()
        require(all(a[1] <= b[0] for a, b in zip(ranges, ranges[1:])))
    return discovered


def snapshot(selected):
    for geometry, row, info in scan_partitions():
        if geometry[0] == selected:
            return (*geometry, check_target(row, info))
    raise ValueError


def candidates():
    matches = []
    for geometry, row, info in scan_partitions():
        if TYPES.get(content(info)) not in ("data", "ARM64 root"):
            continue
        try:
            kind = check_target(row, info)
        except (ValueError, AttributeError, KeyError):
            continue
        matches.append((*geometry, kind))
    return tuple(sorted(matches, key=lambda item: (item[1], item[5])))


def preflight():
    if sys.platform != "darwin":
        print("Storage preflight requires macOS.", file=sys.stderr)
        return 1
    try:
        selected = partition_id(sys.stdin.readline(38).removesuffix("\n"))
        require(snapshot(selected) == snapshot(selected))
    except Exception:
        print("Partition metadata unavailable, ambiguous or unsupported.", file=sys.stderr)
        return 1
    print("One Linux GPT candidate matched. Filesystem and encryption unverified. Disk access blocked.")
    return 0


def main():
    if sys.platform != "darwin":
        print("Storage inventory requires macOS.", file=sys.stderr)
        return 1
    try:
        result = subprocess.run(
            ["/usr/sbin/diskutil", "list", "-plist", "internal", "physical"],
            check=True, capture_output=True, timeout=15,
        )
        report = summarize(result.stdout)
    except (OSError, subprocess.SubprocessError):
        print("Storage inventory unavailable.", file=sys.stderr)
        return 1
    except Exception:
        print("Unrecognized storage inventory format.", file=sys.stderr)
        return 1
    print(report)
    print("Partition types alone cannot confirm filesystems, encryption or bootability.")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--preflight"]:
        sys.exit(preflight())
    if len(sys.argv) != 1:
        sys.exit("Expected no arguments or --preflight.")
    sys.exit(main())
