"""Boot a bare ARM board model under TCG. No disk, network, EL2 or KVM."""
import re
import selectors
import subprocess
import sys
import time

def test():
    command = [
        "qemu-system-aarch64", "-machine", "virt,virtualization=off,secure=off",
        "-accel", "tcg", "-cpu", "max", "-smp", "1", "-m", "256M", "-nodefaults",
        "-display", "none", "-nic", "none", "-monitor", "none", "-serial", "stdio",
        "-kernel", "build/lab.elf",
    ]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(child.stdout, selectors.EVENT_READ)
                deadline = time.monotonic()+35
                result = b""
                while sel.select(max(0, deadline-time.monotonic())):
                    data = child.stdout.read1(4096)
                    if not data:
                        break
                    sys.stdout.buffer.write(data)
                    sys.stdout.flush()
                    result += data
                    if b"FAIL" in result or b"Kernel panic" in result or len(result)>500000:
                        break
                    if re.search(rb"PASS Linux halted, EL1 fiber switches 0x[0-9a-f]{16}\n",result):
                        assert b"Linux version" in result
                        assert b"16 KiB stage 1 active" in result
                        assert result.count(b"EL0 SVC")==10
                        return
            raise SystemExit("No clean EL1 shutdown marker")
        finally:
            child.kill()
            child.wait()

if __name__ == "__main__":
    test()
