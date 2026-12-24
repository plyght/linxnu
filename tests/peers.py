"""Diskless multikernel test. The runner observes UART, never grants a request."""
import selectors
import subprocess
import sys
import time


def run(stall):
    command = [
        "qemu-system-aarch64", "-machine", "virt,virtualization=off,secure=on",
        "-accel", "tcg,thread=multi", "-cpu", "max", "-smp", "3", "-m", "512M",
        "-nodefaults", "-nic", "none", "-display", "none", "-monitor", "none",
        "-serial", "stdio", "-bios", "build/reset.bin",
        "-device", "loader,file=build/a.elf",
        "-device", "loader,file=build/b.elf",
        "-device", "loader,file=build/transfer.bin,addr=0x50004000,force-raw=on",
    ]
    if stall:
        command += ["-device", f"loader,addr=0x50000008,data={stall},data-len=8"]
    marker = (b"PASS stalled after release, both peers live, no reclaim\n" if stall else
              b"PASS 64 refusals, 64 CPU and page transfers, 129 file checks, both halted\n")
    if stall == 2:
        marker = marker.replace(b"release", b"claim")
    sequence = b"AA" if stall else b"AABB"*32+b"A"
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
        try:
            deadline = time.monotonic()+45
            result = b""
            with selectors.DefaultSelector() as sel:
                sel.register(child.stdout, selectors.EVENT_READ)
                while sel.select(max(0, deadline-time.monotonic())):
                    data = child.stdout.read1(4096)
                    if not data:
                        break
                    sys.stdout.buffer.write(data)
                    sys.stdout.flush()
                    result += data
                    if b"FAIL" in result or len(result)>65536:
                        break
                    if marker in result:
                        if b"CPU 2 file checks: "+sequence+b"\n" not in result:
                            raise SystemExit("Unexpected worker ownership trace")
                        return
            raise SystemExit("No conclusive peer test result")
        finally:
            child.kill()
            child.wait()


if __name__ == "__main__":
    for mode in (0, 1, 2):
        run(mode)
