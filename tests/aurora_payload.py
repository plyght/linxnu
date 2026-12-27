import contextlib
import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path


BUILD = "52066624318"
URL = (f"https://github.com/aurora-silicon/alarm-aurora/releases/download/payload-arch-minimal-{BUILD}/"
       f"arch-minimal-build-{BUILD}.zip.part")
PARTS = (
    (1073741824, "2c7c7d1e72ad12df24857f123ebac22e25518dec42b1b4b61394f416f4ec73c9"),
    (1073741824, "cbecb9d546c9ba6d003fe071f2b628bc91288b1bdbd8c5683d625d50d148a1cd"),
    (1073741824, "6f4dd7c011d4d5cc354dd228ce8715c643b50545aa3c2eee09d76fd2183993f8"),
    (185102943, "573835c3a1f59084d9e7ba182e2a2d19eeee5686abd7f42246c6de6b8ac04759"),
)
ARCHIVE_SHA256 = "34c262ce17ce860bb00794a95514ceafd2a0603107e0c81e02b4e2795593151a"
ROOT_SIZE = 4822401024
ROOT_SHA256 = "72771e279d908bb76aa47b1329ae271471c9c9d93919f70525db77b4b39f2e79"


def _copy(source, target, size, expected, archive=None):
    digest = hashlib.sha256()
    while size:
        block = source.read(min(size, 1 << 20))
        if not block:
            return False
        size -= len(block)
        digest.update(block)
        if archive is not None:
            archive.update(block)
        target.write(block)
    return not source.read(1) and digest.hexdigest() == expected


def _download(target):
    digest = hashlib.sha256()
    deadline = time.monotonic() + 900
    for index, (size, expected) in enumerate(PARTS):
        offset = target.tell()
        for attempt in range(3):
            if attempt:
                time.sleep(2 ** attempt)
                target.seek(offset)
                target.truncate()
            remaining = int(deadline - time.monotonic())
            if remaining <= 0:
                raise TimeoutError("Aurora payload download timed out")
            command = ["/usr/bin/curl", "-q", "--fail", "--silent", "--location", "--max-redirs", "5",
                       "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "20",
                       "--max-time", str(min(remaining, 360)), "--max-filesize", str(size), URL + f"{index:02d}"]
            trial = digest.copy()
            with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL) as process:
                try:
                    if _copy(process.stdout, target, size, expected, trial) and not process.wait():
                        digest = trial
                        break
                finally:
                    if process.poll() is None:
                        process.kill()
        else:
            raise ValueError(f"Could not download and verify Aurora part {index + 1}")
        print(f"Verified Aurora part {index + 1} of {len(PARTS)}", flush=True)
    if digest.hexdigest() != ARCHIVE_SHA256:
        raise ValueError("Aurora payload digest mismatch")
    target.seek(0)


@contextlib.contextmanager
def root_image():
    with tempfile.TemporaryDirectory(prefix="linxnu-aurora-") as directory:
        if shutil.disk_usage(directory).free < ROOT_SIZE + sum(size for size, _ in PARTS):
            raise OSError("Insufficient free space for the Aurora payload and root image")
        root = Path(directory).resolve() / "root.img"
        with tempfile.TemporaryFile(dir=directory) as archive:
            _download(archive)
            with zipfile.ZipFile(archive) as payload:
                entries = [item for item in payload.infolist() if item.filename == root.name]
                if len(entries) != 1 or entries[0].orig_filename != root.name or entries[0].file_size != ROOT_SIZE:
                    raise ValueError("Unexpected Aurora root image entry")
                with payload.open(entries[0]) as source, root.open("xb") as output:
                    if not _copy(source, output, ROOT_SIZE, ROOT_SHA256):
                        raise ValueError("Aurora root image digest mismatch")
                    output.flush()
                    os.fchmod(output.fileno(), 0o400)
        info = root.lstat()
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o400 or info.st_nlink != 1 or
                info.st_size != ROOT_SIZE or info.st_uid != os.geteuid()):
            raise ValueError("Unexpected Aurora root image file")
        yield root
