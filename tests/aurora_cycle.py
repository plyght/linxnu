import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

from aurora_blocks import restore_fixture, write_fixture
from aurora_boot import boot, require
from aurora_payload import ROOT_SIZE, root_image


KERNEL = "7.4.0-aurora22"
INIT = Path("build/aurora-boot-init")
PREPARED = Path("build/aurora-prepared.blocks")
EDITED = Path("build/aurora-edited.blocks")


def send(image, disk, target):
    digest = write_fixture(image, disk, target)
    with target.with_suffix(".sha256").open("x") as output:
        print(digest, file=output)
    print(f"PASS captured {target.stat().st_size} bytes of disposable test data for the next runner", flush=True)


def receive(image, source, disk):
    expected = os.environ.get("LINXNU_FIXTURE_SHA256")
    require(expected and restore_fixture(image, source, disk) == expected, "Unexpected Aurora test volume")
    print(f"PASS matched the previous runner's entire {ROOT_SIZE:,}-byte filesystem", flush=True)


def check(disk):
    fd = disk.fileno()
    subprocess.run(["btrfs", "check", "--readonly", "--check-data-csum", f"/proc/self/fd/{fd}"],
                   stdin=subprocess.DEVNULL, pass_fds=(fd,), check=True, timeout=240)
    print("PASS offline Btrfs structure and data checksums", flush=True)


def cycle(image, disk, prepare):
    if prepare:
        with image.open("rb") as source:
            shutil.copyfileobj(source, disk, 1 << 20)
        disk.flush()
        boot(disk.fileno(), INIT, writable=True, kernel=KERNEL, provision=True)
        check(disk)
        send(image, disk, PREPARED)
    else:
        receive(image, EDITED, disk)
        with open(f"/proc/self/fd/{disk.fileno()}", "rb") as reader:
            boot(reader.fileno(), INIT, kernel=KERNEL, vim=True)
            require(hashlib.file_digest(reader, "sha256").hexdigest() == os.environ["LINXNU_FIXTURE_SHA256"],
                    "Read-only boot changed the disposable filesystem")
            check(reader)
        print("PASS the Aurora kernel saw the Mac edit without changing the filesystem")


def main():
    require(sys.platform == "linux" and os.getuid() == os.geteuid() != 0 and
            sys.argv[1:] in (["prepare"], ["readback"]), "Expected prepare or readback on a Linux runner")
    with root_image() as image, os.fdopen(os.memfd_create("aurora-arch-minimal-root"), "w+b") as disk:
        os.fchmod(disk.fileno(), 0o600)
        cycle(image, disk, sys.argv[1] == "prepare")


if __name__ == "__main__":
    main()
