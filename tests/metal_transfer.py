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


def check_upload(log, cpu, total):
    report = re.findall(rb"Niri shared uploads (\d+) Metal snapshots, (\d+) native uploads, "
                        rb"(\d+)/(\d+) pools verified, (\d+) bytes matched", log)
    sizes = [(int(w), int(h)) for w, h in re.findall(rb"Niri verified BGRA pool (\d+)x(\d+)", log)]
    blits = re.findall(rb"Metal BGRA blits (\d+) snapshots, (\d+) bytes", log)
    if cpu:
        if report or sizes or blits:
            raise ValueError("Forced CPU transfer attempted a Metal import")
        return
    if len(report) != 1:
        raise ValueError("Missing Niri upload report")
    gpu, native, verified, pools, count = map(int, report[0])
    if native or gpu != total or verified != pools or len(sizes) != verified or not 3 <= verified <= gpu:
        raise ValueError("Niri Metal uploads disagree with Weston submissions")
    if len(set(sizes)) != 2 or sizes[0] != sizes[-1]:
        raise ValueError("Niri did not import both Weston sizes and return to the first")
    submitted = re.findall(rb"Weston EGL submitted (\d+) BGRA bytes", log)
    if len(submitted) != 1 or int(submitted[0]) != count or not count:
        raise ValueError("Niri upload bytes disagree with negotiated sizes")
    if blits != [(report[0][0], submitted[0])]:
        raise ValueError("Metal blits disagree with the Weston frame and byte counts")
    print(f"PASS {gpu} Niri Metal snapshots across {pools} verified pools, {count} bytes", flush=True)


def check_pipeline(log, cpu, total, overlap):
    records = re.findall(rb"Metal (export|import) (\d+) submitted, (\d+) deferred, (\d+) completed, "
                         rb"(\d+) CPU waits, (\d+\.\d+) us total wait, (\d+) GPU samples, "
                         rb"(\d+\.\d+) us total GPU", log)
    if cpu:
        if records:
            raise ValueError("Forced CPU path submitted a Metal transfer")
        return
    if sorted(item[0] for item in records) != [b"export", b"import"]:
        raise ValueError("Missing Metal command completion records")
    for stage, submitted, deferred, completed, waits, duration, samples, elapsed in records:
        sent, pending, done, blocked, stamps = map(int, (submitted, deferred, completed, waits, samples))
        if sent != total or done != sent or max(pending, blocked, stamps) > sent:
            raise ValueError("Unbalanced Metal transfer commands")
        if (not overlap and pending) or (overlap and stage == b"export" and not pending):
            raise ValueError("Unexpected Metal export schedule")
        if overlap and not pending:
            print("SKIP Metal import overlap, no external event wait was accepted", flush=True)
        wall = float(duration) / done
        average = f"{float(elapsed) / stamps:.1f} us GPU mean" if stamps else "GPU timestamps unavailable"
        print(f"PASS Metal {stage.decode()} {done} completed, {pending} deferred, "
              f"{blocked} waits, {wall:.1f} us wait per command, {average}", flush=True)


def run(cpu, args):
    env = dict(os.environ, LINXNU_METAL_UPLOAD="verify")
    env.setdefault("LINXNU_METAL_PIPELINE", "1")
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
    check_upload(process.stderr, cpu, total)
    check_pipeline(process.stderr, cpu, total, env["LINXNU_METAL_PIPELINE"] == "1")
    path = "CPU copies" if cpu else "GPU transfers into shared memory"
    print(f"PASS {total} Weston frames via {path}", flush=True)


if __name__ == "__main__":
    for forced in (True, False):
        run(forced, sys.argv[1:])
