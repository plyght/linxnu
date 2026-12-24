import re
import sys
import tempfile
from pathlib import Path

from volumes import digest, invoke

SHARED = rb"""set -eu
test "$TMPDIR" = /tmp
test -d "$XDG_RUNTIME_DIR"
test -d /dev/shm
test -c /dev/null
test -c /dev/zero
test ! -e /tmp/marker
test ! -e "$XDG_RUNTIME_DIR/marker"
test ! -e /dev/shm/marker
for path in /proc/self /proc/1 /proc/kcore /proc/mounts /proc/sys /run/proc /dev/mem /dev/disk /dev/sda /volume; do
    test ! -e "$path"
done
echo parent > /tmp/marker
sh -ec 'read -r value < /tmp/marker; test "$value" = parent
echo child > "$XDG_RUNTIME_DIR/marker"
echo memory > /dev/shm/marker'
read -r value < "$XDG_RUNTIME_DIR/marker"
test "$value" = child
read -r value < /dev/shm/marker
test "$value" = memory
echo discarded > /dev/null
if read -r value < /dev/null; then exit 11; fi
read -r version < /proc/version
case "$version" in "Linux version "*) ;; *) exit 12;; esac
read -r key total unit < /proc/meminfo
test "$key" = MemTotal:
test "$total" -gt 0
test "$unit" = kB
read -r up idle < /proc/uptime
test -n "$up"
test -n "$idle"
read -r fs < /proc/filesystems
test -n "$fs"
for path in /etc/unexpected /proc/version /proc/other /dev/other; do
    if echo forbidden > "$path"; then exit 13; fi
done
"""

ALPINE = rb"""uid=$(id -u)
test "$XDG_RUNTIME_DIR" = "/run/user/$uid"
test "$(stat -c '%a:%u' "$XDG_RUNTIME_DIR")" = "700:$uid"
test "$(stat -c '%a' /tmp)" = 1777
test "$(stat -c '%a' /dev/shm)" = 1777
dd if=/dev/zero of=/tmp/zero bs=16384 count=8 2>/dev/null
test "$(wc -c < /tmp/zero)" -eq 131072
test "$(tr -d '\000' < /tmp/zero | wc -c)" -eq 0
test "$(uname -r)" = "$(awk '{print $3}' /proc/version)"
"""

ARCH = rb"""test "$XDG_RUNTIME_DIR" = "/run/user/$EUID"
test -O "$XDG_RUNTIME_DIR"
test -k /tmp
test -k /dev/shm
lua -e 'local f=assert(io.open("/dev/zero","rb"))
assert(f:read(131072)==string.rep("\0",131072))
assert(f:close())'
"""

END = rb"""echo ok
cd "$XDG_RUNTIME_DIR"
exec 9>open
exit 37
"""

FRESH = rb"""set -eu
test ! -e /tmp/marker
test ! -e "$XDG_RUNTIME_DIR/marker"
test ! -e "$XDG_RUNTIME_DIR/open"
test ! -e /dev/shm/marker
echo ok
exit 0
"""


def session(command, cwd, image, script, status):
    before = digest(image)
    with image.open("rb") as f:
        result = invoke(command, cwd, f.fileno(), script=script)
    if digest(image) != before:
        raise SystemExit("Release image changed")
    if (result.returncode != status or result.stdout != b"ok\n" or
            result.stderr.count(b"Read-only file system") != (4 if status else 0) or
            not re.search(rb"PASS (ext4|btrfs) unmounted,", result.stderr)):
        raise SystemExit(f"Unexpected runtime result {result!r}")


def test(family, command):
    base = Path("build/roots" if family == "alpine" else "build/arch-roots")
    script = SHARED + (ALPINE if family == "alpine" else ARCH) + END
    with tempfile.TemporaryDirectory() as folder:
        cwd = Path(folder)
        for name in ("ext4", "btrfs-16"):
            image = base / (name + ".img")
            session(command, cwd, image, script, 37)
            session(command, cwd, image, FRESH, 0)
            print(f"PASS {family} {name} runtime directories, devices, selected proc files and clean restart")


if __name__ == "__main__":
    if len(sys.argv) < 3 or sys.argv[1] not in ("alpine", "arch"):
        raise SystemExit("Use alpine|arch command")
    test(sys.argv[1], [str(Path(a).absolute()) if Path(a).exists() else a for a in sys.argv[2:]])
