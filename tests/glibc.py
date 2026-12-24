import re
import sys
import tempfile
from pathlib import Path

from volumes import digest, invoke, reject, table


def programs(runner, cwd):
    def run(name, args=(), data=b"", status=0):
        command = [*runner, str(Path("build", "glibc-" + name).absolute())]
        result = invoke(command, cwd, None, script=data, extra=args)
        if result.returncode != status:
            raise SystemExit(f"Unexpected status for {name}, {result.returncode} {result.stderr!r}")
        return result

    version = run("true", ("--version",))
    if not version.stdout.startswith(b"true (GNU coreutils) 9.7\nPackaged by Debian (9.7-3)\n"):
        raise SystemExit("Unexpected GNU coreutils package")
    if run("true").stdout or run("uname", ("-s",)).stdout != b"Linux\n":
        raise SystemExit("Unexpected Debian true or uname result")
    if run("echo", ("-e", "A\\tB", "arg with spaces")).stdout != b"A\tB arg with spaces\n":
        raise SystemExit("Argument or escape processing failed")
    run("echo", ("x" * 4096,), status=64)
    run("echo", ("x",) * 32, status=64)
    binary = bytes(range(256)) * 65 + b"\0"
    if run("cat", data=binary).stdout != binary:
        raise SystemExit("Binary input changed")
    if run("cat", ("-n",), b"abc\ndef\n").stdout != b"     1\tabc\n     2\tdef\n":
        raise SystemExit("GNU cat line numbering failed")
    script = b"""echo "$0 $$"
echo 'value=7' > note
echo 'printf "res=%d\\n" "$((value*value))"' >> note
. ./note
echo "red green" > note
read -r a b < note
echo "$b $a"
if echo changed > /outside; then exit 19; fi
if echo changed > ../escape; then exit 20; fi
exit 17
"""
    result = run("dash", ("-s",), script, 17)
    if (result.stdout != b"/usr/bin/dash 1\nres=49\ngreen red\n" or
            result.stderr.count(b"Permission denied") != 2 or (cwd.parent / "escape").exists()):
        raise SystemExit(f"Debian shell file test failed, {result!r}")
    missing = run("cat", ("note", "../escape", "/outside"), status=1)
    if (missing.stdout or missing.stderr.count(b"Permission denied") != 2 or
            b"note: No such file or directory" not in missing.stderr):
        raise SystemExit(f"Unexpected Linux file visibility, {missing!r}")
    print("PASS Debian glibc, ld.so, three RELRO pages, true, uname, echo, cat and dash")


def volumes(command, cwd):
    reject(invoke(command, cwd, None, script=b"", extra=("os-release",)))
    for kind in ("ext4", "btrfs"):
        sample = Path("build", "sample." + kind)
        disk = cwd.parent / "test.img"
        table(sample, disk, 4096)
        before = digest(disk)
        with disk.open("rb") as image:
            result = invoke(command, cwd, image.fileno(), 4096, b"stdin\n", ("os-release", "-", "./os-release"))
        stats = re.search(rb"PASS (ext4|btrfs) unmounted, (\d+) reads, (\d+) bytes requested, (\d+) bytes available",
                          result.stderr)
        if (result.returncode or result.stdout != b"ID=linxnu-test\nstdin\nID=linxnu-test\n" or
                not stats or stats[1].decode() != kind or int(stats[2]) < 1 or
                not 65537 < int(stats[3]) < int(stats[4]) or int(stats[4]) != sample.stat().st_size or
                digest(disk) != before):
            raise SystemExit(f"GNU cat read-only {kind} test failed, {result!r}")
        print(f"PASS GNU cat, {kind} on GPT, stdin and two file opens, image unchanged")


if __name__ == "__main__":
    args = [str(Path(a).absolute()) if Path(a).exists() else a for a in sys.argv[1:]]
    with tempfile.TemporaryDirectory() as directory:
        cwd = Path(directory) / "work"
        cwd.mkdir()
        if args[:1] == ["--volume"]:
            if len(args) < 2:
                raise SystemExit("Missing volume executable")
            volumes(args[1:], cwd)
        else:
            programs(args, cwd)
