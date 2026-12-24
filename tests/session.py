import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from volumes import digest, invoke, table


SCENARIO = b"""set -e
mkdir -p /tmp/jobs
cd /tmp/jobs
echo first > source
export MESSAGE='from child'
sh -c 'echo "$MESSAGE" >> source; cd /; pwd'
pwd
cat source
ln -s source link
readlink link
cp link copy
mv copy moved
ln moved sibling
rm moved
cat sibling | tr a-z A-Z | sort
ls -1
umask 027
touch modes
stat -c %a modes
echo 'echo script="$1"' > command
chmod +x command
./command "two words"
exec 5<source
sh -c 'read -r x <&5; echo "one=$x"'
read -r x <&5
echo "two=$x"
exec 5<&-
printf 'z\\na\\na\\n' | sort | uniq > sorted
echo "lines=$(wc -l < sorted)"
seq 1 50000 | grep 7 | wc -l
/bin/busybox uname -s
sh -c 'echo background > out; exit 14' &
pid=$!
wait "$pid" || echo "status=$?"
cat out
if sh -c 'exit 5'; then exit 91; else echo "child=$?"; fi
if cat absent 2>errors; then exit 92; fi
grep -q absent errors
echo safe > ../inside-only
exit 17
"""
EXPECTED = b"""/
/tmp/jobs
first
from child
source
FIRST
FROM CHILD
link
sibling
source
640
script=two words
one=first
two=from child
lines=2
17195
Linux
status=14
background
child=5
"""
VOLUME = b"""set -e
pwd
cat os-release
tr a-z A-Z < os-release | sort
cat os-release > /tmp/copied
cat /tmp/copied
cd ../usr/lib/linxnu
wc -c < marker
sha256sum marker
if echo changed > marker; then exit 10; fi
"""


def run(command, cwd, script, status=0):
    result = subprocess.run(command, cwd=cwd, input=script, capture_output=True, timeout=60)
    if result.returncode != status or list(cwd.iterdir()) or (cwd.parent / "inside-only").exists():
        raise SystemExit(f"Unexpected session result {result!r}")
    return result


def test(command, cwd):
    result = run(command, cwd, SCENARIO, 17)
    if result.stdout != EXPECTED or result.stderr:
        raise SystemExit(f"Unexpected shell transcript {result!r}")
    fresh = run(command, cwd, b"test ! -e /tmp/jobs && echo clean\nexec /bin/echo 'new image'\necho broken\n")
    if fresh.stdout != b"clean\nnew image\n" or fresh.stderr:
        raise SystemExit(f"exec or fresh filesystem failed {fresh!r}")
    denied = run(command, cwd, b"if /usr/bin/not-present; then exit 2; fi\necho returned\n")
    if denied.stdout != b"returned\n" or b"not found" not in denied.stderr:
        raise SystemExit(f"Unexpected missing program result {denied!r}")
    print("PASS Alpine processes, exec, child status, shared Linux file offsets, links, scripts and large pipes")


def volumes(command, cwd):
    data = bytes((i * 37 + i // 4096 + 11) % 256 for i in range(65537))
    expected = (b"/sample/etc\nID=linxnu-test\nID=LINXNU-TEST\nID=linxnu-test\n65537\n" +
                hashlib.sha256(data).hexdigest().encode() + b"  marker\n")
    for kind in ("ext4", "btrfs"):
        disk = cwd.parent / "disk.img"
        table(Path("build", "sample." + kind), disk, 4096)
        before = digest(disk)
        with disk.open("rb") as image:
            result = invoke(command, cwd, image.fileno(), 4096, script=VOLUME)
        if (result.returncode or result.stdout != expected or b"Read-only file system" not in result.stderr
                or f"PASS {kind} unmounted".encode() not in result.stderr or digest(disk) != before):
            raise SystemExit(f"Unexpected {kind} process session result {result!r}")
        print(f"PASS {kind} on GPT, child programs read Linux data and writes stayed in RAM")


if __name__ == "__main__":
    args = sys.argv[1:]
    volume = args[:1] == ["--volume"]
    if volume:
        args.pop(0)
    if not args:
        raise SystemExit("Missing test command")
    command = [str(Path(a).absolute()) if os.path.exists(a) else a for a in args]
    with tempfile.TemporaryDirectory() as directory:
        cwd = Path(directory) / "work"
        cwd.mkdir()
        (volumes if volume else test)(command, cwd)
