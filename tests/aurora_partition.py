import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from attached import attached, require
from aurora_payload import BUILD, ROOT_SIZE, root_image
from session import command_stream, media_handles, root_service
from volumes import digest, table

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from desktop_inputs import compare
from installed import reader
from media import RELEASED, check_commands


def inspect(source):
    with source as files:
        total, profiles = compare(files)
        differences = profiles["aurora"]
        require(total == 184 and len(differences["Missing"]) == 85 and
                not differences["Different"] and not differences["Could not verify"],
                "Unexpected files on the signed Aurora root")
        require(not {"niri", "quickshell"}.intersection(files.inventory()), "Expected the minimal installer")
        commands, _ = files.select(2, ("cat",))
    require(files.released and len(commands.programs) == 2, "Incomplete read-only selection")
    print("PASS 99 matching desktop inputs on the minimal Aurora root, no Niri or Quickshell", flush=True)
    return commands, files


def exercise(service, client, source, work, errors):
    with root_service(service, source, work, errors) as root:
        require(check_commands(root) == {"bash": True, "cat": True}, "Installed commands changed")
        with command_stream(client, root, work, errors) as (channel, shell):
            channel.settimeout(60)
            channel.sendall(b'printf "%s\\n" "$BASH_VERSION"\n'
                            b'while IFS= read -r line; do if test "$line" = "[aurora]"; then '
                            b'echo aurora; break; fi; done < /etc/pacman.conf\n'
                            b'test -d /home && test -f /etc/fstab && cat /etc/arch-release && exit 37; exit 39\n')
            channel.shutdown(socket.SHUT_WR)
            with channel.makefile("rb") as output:
                data = output.read(1024)
            require(shell.wait(timeout=30) == 37 and data == b"5.3.20(1)-release\naurora\n\n",
                    "Aurora Bash and cat did not read the expected files")
    print(f"PASS installed Bash 5.3.20 and cat checked /home and read system files on Aurora {BUILD}", flush=True)


def run(after_read=None):
    require(sys.platform == "darwin" and platform.machine() == "arm64" and os.getuid() == os.geteuid() != 0 and
            len(sys.argv) == 1, "Use an unprivileged Apple silicon test runner without arguments")
    with root_image() as image, tempfile.TemporaryDirectory(dir="build", prefix="aurora-read-") as directory:
        require(shutil.disk_usage(image.parent).free >= ROOT_SIZE + (256 << 20), "Insufficient space for test GPT")
        path = image.parent / "test.img"
        uid = uuid4()
        table(image, path, 4096, selected=uid.bytes_le)
        path.chmod(0o400)
        total = path.stat().st_size
        require(total == ROOT_SIZE + (3 << 20), "Wrong test geometry")
        before = digest(path)
        target = Path(directory).resolve()
        work = target / "work"
        work.mkdir()
        with attached(path, sector=4096) as (parent, child, fd):
            selection = (uid, parent, child, total, 4096, 2 << 20, ROOT_SIZE, "ARM64 root")
            commands, files = inspect(reader([Path("build/fixture-inspect").resolve()],
                                             media_handles(fd, selection), RELEASED))
            commands.write(files, target / "commands.s")
            subprocess.run(["make", "mac-aurora-commands", "AURORA_WORK=" + directory], check=True)
            with tempfile.TemporaryFile() as errors:
                exercise([target / "service"], [target / "client"], media_handles(fd, selection), work, errors)
                log = os.pread(errors.fileno(), 16384, 0)
                require(log.count(RELEASED) == 1 and log.count(b"PASS btrfs unmounted, ") == 1,
                        "Missing Btrfs shutdown or claim release")
        require(not os.listdir(work) and digest(path) == before, "Test GPT or work directory changed")
        print("PASS both read-only claims released and the full 4096-byte-sector GPT unchanged after detach")
        if after_read:
            path.unlink()
            after_read(image, path, work)


if __name__ == "__main__":
    run()
