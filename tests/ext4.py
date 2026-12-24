import subprocess
import sys
import tempfile
from pathlib import Path


def test(command):
    script = b"""read -r release < os-release || exit 11
echo "read=$release"
if echo changed > os-release; then exit 12; fi
if echo created > new-file; then exit 13; fi
read -r again < os-release || exit 14
echo "again=$again"
exit 0
"""
    with tempfile.TemporaryDirectory() as directory:
        rejected = subprocess.run([*command, "unexpected-path"], cwd=directory,
                                  input=b"", capture_output=True, timeout=15)
        if rejected.returncode != 64 or rejected.stdout:
            raise SystemExit("The sample reader must refuse external paths")
        result = subprocess.run(command, input=script, cwd=directory, capture_output=True, timeout=60)
        if list(Path(directory).iterdir()):
            raise SystemExit("A shell file reached macOS or the host test directory")
    sys.stdout.buffer.write(result.stdout)
    sys.stderr.buffer.write(result.stderr)
    if (result.returncode or result.stdout != b"read=ID=linxnu-test\nagain=ID=linxnu-test\n" or
            result.stderr.count(b"Read-only file system") != 2 or
            b"PASS ext4 read-only session, unmounted and 16 MiB unchanged" not in result.stderr):
        raise SystemExit("Linux ext4 sample failed")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Missing test executable")
    test([str(Path(arg).absolute()) if Path(arg).exists() else arg for arg in sys.argv[1:]])
