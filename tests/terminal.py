import os
import re
import selectors
import subprocess
import sys
import time

BOARD = [
    "qemu-system-aarch64", "-machine", "virt,virtualization=off,secure=off",
    "-accel", "tcg", "-cpu", "max", "-smp", "1", "-m", "256M", "-nodefaults",
    "-display", "none", "-nic", "none", "-monitor", "none", "-serial", "stdio",
    "-kernel", "build/terminal.elf",
]
READY = b"BusyBox ready\n"
STATUS = re.compile(rb"\nexit status ([0-9a-f]{16})\n")


def run(script=None):
    output = bytearray()
    deadline = time.monotonic() + 45
    launched = False
    with subprocess.Popen(BOARD, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT) as board:
        try:
            with selectors.DefaultSelector() as events:
                events.register(board.stdout, selectors.EVENT_READ)
                while True:
                    timeout = None if launched and script is None else max(0, deadline-time.monotonic())
                    ready = events.select(timeout)
                    if not ready:
                        raise SystemExit("Timeout waiting for BusyBox")
                    for key, _ in ready:
                        data = os.read(key.fd, 4096)
                        if key.fileobj is sys.stdin:
                            if not data:
                                events.unregister(sys.stdin)
                                data = b"\x04"
                            board.stdin.write(data)
                            board.stdin.flush()
                            continue
                        if not data:
                            raise SystemExit("Board stopped before Linux shutdown")
                        output.extend(data)
                        sys.stdout.buffer.write(data)
                        sys.stdout.flush()
                        if not launched and READY in output:
                            launched = True
                            if script is None:
                                print("Enter shell builtins, one line at a time. Type exit to quit.", flush=True)
                                events.register(sys.stdin, selectors.EVENT_READ)
                            else:
                                board.stdin.write(script)
                                board.stdin.flush()
                        if b"\nHALTED\n" in output and (script is not None or STATUS.search(output)):
                            status = STATUS.search(output)
                            if not launched or not status:
                                raise SystemExit("Missing BusyBox status")
                            return int(status[1], 16), output.split(READY, 1)[1].split(b"\nexit status ", 1)[0]
                        if (not launched or script is not None) and (b"Kernel panic" in output or b"FAIL " in output):
                            raise SystemExit("Board failure")
                        if len(output) > 262144:
                            if script is not None or not launched:
                                raise SystemExit("Excess output")
                            del output[:-4096]
        finally:
            board.kill()
            board.wait()


def test():
    script = b"""pwd
echo "$0"
type echo
for n in 1 2 3; do echo $((n * n)); done
echo 'n=17' > calc
echo 'echo "answer=$((n*3))"' >> calc
. ./calc
echo 'alpha beta' > note
read -r value < note
printf 'read=%s\\n' "$value"
read -r entered
from-uart
echo "input=$entered"
echo blocked > ../escape
echo "denied=$?"
echo "stdout restored"
exit 0
"""
    status, text = run(script)
    if status or not text.startswith(b"/\n/bin/sh\necho is a shell builtin\n1\n4\n9\nanswer=51\nread=alpha beta\ninput=from-uart\n"):
        raise SystemExit("Shell or ramfs results differ")
    if not text.endswith(b"Permission denied\ndenied=1\nstdout restored\n"):
        raise SystemExit("Unsafe path or lost stdout")
    status, text = run(b"read x < note\necho fresh=$?\nexit 21\n")
    if status != 21 or not text.endswith(b"no such file\nfresh=1\n"):
        raise SystemExit("Unexpected exit status or ramfs persisted")
    print("PASS unchanged arm64 BusyBox shell, scripts, ramfs, boundary checks and fresh boot")


if __name__ == "__main__":
    if sys.argv[1:] == ["--interactive"]:
        try:
            raise SystemExit(run()[0])
        except KeyboardInterrupt:
            raise SystemExit(130)
    test()
