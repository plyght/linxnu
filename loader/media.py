import argparse
import contextlib
import os
import stat
import sys
from pathlib import Path

from elf import require
from installed import reader
from session import media_handles, selection_bytes
from storage import partition_id, snapshot

BUILD = Path(__file__).resolve().parents[1] / "build"
RELEASED = b"PASS selected child read-only, claim released\n"
TARGETS = ("bash", "niri", "quickshell", "foot")


@contextlib.contextmanager
def selected(uid):
    require(sys.platform == "darwin" and os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid(),
            "Expected an unprivileged macOS process")
    selection = snapshot(uid)
    selection_bytes(selection)
    require(selection[0] == uid and snapshot(uid) == selection, "Partition metadata changed")
    path = Path("/dev", selection[2])
    node = path.lstat()
    require(stat.S_ISBLK(node.st_mode), "Missing partition device")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        current = os.fstat(fd)
        require(stat.S_ISBLK(current.st_mode) and os.path.samestat(node, current) and
                node.st_rdev == current.st_rdev and snapshot(uid) == selection, "Partition changed on open")
        yield fd, selection
        final = path.lstat()
        require(os.path.samestat(node, final) and node.st_rdev == final.st_rdev and
                snapshot(uid) == selection, "Partition changed during inspection")
    finally:
        os.close(fd)


def summary(files):
    names = files.inventory()
    choices = [name for name in TARGETS if name in names]
    result = [f"Found {len(names)} eligible commands in /usr/bin."]
    if not choices or choices[0] != "bash":
        return result + ["No compatible Bash entry found."]
    try:
        graphs = files.programs(choices)
    except ValueError:
        return result + ["The installed command set or its dependencies need more adapter support."]
    result.append("Resolved " + ", ".join(graph[0].name for graph in graphs) + ".")
    result.append(f"Read {len(files.paths)} distinct ELF files. No installed programs were started.")
    return result


def inspect(uid):
    with selected(uid) as (fd, selection), reader(
            [BUILD / "media-inspect"], media_handles(fd, selection), RELEASED) as files:
        result = summary(files)
    return result


def main():
    parser = argparse.ArgumentParser(description="Inspect an unmounted internal Linux partition read-only")
    parser.add_argument("--inspect", action="store_true", required=True,
                        help="Read one Linux GPT PARTUUID from standard input")
    parser.parse_args()
    try:
        result = inspect(partition_id(sys.stdin.readline(38).removesuffix("\n")))
    except PermissionError:
        print("macOS denied access. Inspection stopped.", file=sys.stderr)
        return 1
    except Exception:
        print("Could not verify, claim or inspect this partition. No results accepted.", file=sys.stderr)
        return 1
    print(*result, "Read-only inspection finished. The claim was released.", sep="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
