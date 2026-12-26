import os
from pathlib import Path
import re
import subprocess
import sys


def check(log, cpu):
    reports = re.findall(rb"Weston Metal shared memory (\d+) GPU transfers, (\d+) CPU copies, "
                         rb"(\d+)/(\d+) pools verified", log)
    frames = re.findall(rb"Wayland EGL shared buffers (\d+) submitted,", log)
    if len(reports) != 1 or len(frames) != 1:
        raise ValueError("Missing Weston Metal transfer report")
    gpu, copies, verified, pools = map(int, reports[0])
    total = int(frames[0])
    sync = re.findall(rb"Weston transfer sync (Metal shared event|glFinish)", log)
    if sync != ([b"glFinish"] if cpu else [b"Metal shared event"]):
        raise ValueError("Unexpected renderer synchronization")
    if total < 4 or gpu + copies != total or verified != pools:
        raise ValueError("Weston Metal transfer counts disagree")
    if cpu:
        if pools or gpu:
            raise ValueError("Forced CPU transfer used a Metal pool")
    elif copies or not 2 <= pools <= total:
        raise ValueError("Expected verified Metal writes into every shared pool")
    return total


def run(cpu, args):
    env = dict(os.environ)
    if cpu:
        env["LINXNU_METAL_SHM"] = "cpu"
    else:
        env.pop("LINXNU_METAL_SHM", None)
    script = Path(__file__).with_name("desktop_session.py")
    process = subprocess.run([sys.executable, "-B", script, "metal", "--egl", *args],
                             env=env, stderr=subprocess.PIPE)
    sys.stderr.buffer.write(process.stderr)
    process.check_returncode()
    total = check(process.stderr, cpu)
    path = "CPU copies" if cpu else "GPU transfers into shared memory"
    print(f"PASS {total} Weston frames via {path}", flush=True)


if __name__ == "__main__":
    for forced in (True, False):
        run(forced, sys.argv[1:])
