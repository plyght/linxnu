import os
import re

from winit import WIDTH, require


def check_transfer(log, mode, frames, source="Qt"):
    require(source in ("Qt", "App"), "Unknown GLES client")
    label = source.encode()
    total = sum(frames)
    pools = 2 * len(frames)
    sizes = [(int(w), int(h)) for w, h in re.findall(rb"Niri verified BGRA pool (\d+)x(\d+)", log)]
    submitted = list(map(int, re.findall(label + rb" EGL submitted (\d+) BGRA bytes", log)))
    require(len(submitted) == len(frames) and all(submitted), f"Missing {source} transfer bytes")
    cpu = os.environ.get("LINXNU_METAL_SHM") == "cpu"
    if mode == "metal":
        sync = re.findall(label + rb" transfer sync (Metal shared event|glFinish)", log)
        require(sync == [b"glFinish" if cpu else b"Metal shared event"] * len(frames),
                f"Unexpected {source} synchronization")
        reports = re.findall(label + rb" Metal shared memory (\d+) GPU transfers, (\d+) CPU copies, "
                             rb"(\d+)/(\d+) pools verified", log)
        expected = (0, total, 0, 0) if cpu else (total, 0, pools, pools)
        require(len(reports) == 1 and tuple(map(int, reports[0])) == expected,
                f"{source} transfer counts disagree with submissions")
        exports = re.findall(rb"Metal " + label + rb" export (\d+) submitted, (\d+) deferred, (\d+) completed", log)
        require([tuple(map(int, entry)) for entry in exports] == ([] if cpu else [(total, 0, total)]),
                f"Incomplete synchronous {source} exports")
    uploads = re.findall(rb"Niri shared uploads (\d+) Metal snapshots, (\d+) native uploads, "
                         rb"(\d+)/(\d+) pools verified, (\d+) bytes matched", log)
    if cpu:
        require(not uploads and not sizes, "Forced CPU transfer attempted a Metal import")
        print(f"PASS {source} forced CPU copies for {total} frames")
        return
    require(len(uploads) == 1, "Missing Niri upload report")
    gpu, native, verified, count, matched = map(int, uploads[0])
    require((gpu, native) == ((total, 0) if mode == "metal" else (0, total)),
            f"Niri uploads disagree with {source} submissions")
    require(verified == count == len(sizes) == pools and (source != "Qt" or sizes.count((WIDTH, 32)) == 2) and
            len(set(sizes)) == len(frames), f"Unverified or missing {source} buffer dimensions")
    areas = sorted(4 * w * h for w, h in sizes)
    frame_sizes = [size // n for size, n in zip(submitted, frames) if size % n == 0]
    require(matched == sum(submitted) and areas == sorted(frame_sizes * 2),
            f"Niri upload bytes disagree with {source} submissions")
    print(f"PASS Niri matched {matched} bytes from {total} {source} frames across {pools} verified pools")


def check_buffers(log, mode, windows, source):
    for label in (b"EGL shared", b"GPU"):
        reports = re.findall(rb"Wayland " + label + rb" buffers (\d+) submitted, (\d+) released, "
                             rb"(\d+) callbacks, (\d+) peak in flight", log)
        require(len(reports) == (1 if label == b"GPU" else windows), "Missing EGL buffer accounting")
        for report in reports:
            sent, released, done, peak = map(int, report)
            require(sent == released == done and sent >= 3 and peak in (1, 2), "Incomplete EGL buffer retirement")
            print(f"PASS {label.decode()} released and acknowledged {sent} frames, peak {peak}")
        if label == b"EGL shared" and os.environ.get(f"LINXNU_{source.upper()}_TRANSFER") == "verify":
            check_transfer(log, mode, [int(entry[0]) for entry in reports], source)
