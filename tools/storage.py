import plistlib
import subprocess
import sys
from collections import Counter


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
    sys.exit(main())
