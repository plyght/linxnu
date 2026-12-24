"""Compare the original ELF text with the built-in Mac fixture, including literals."""
from pathlib import Path
import struct


def branch(pc, target, link=False):
    return (0x94000000 if link else 0x14000000) | (((target-pc)//4) & 0x3ffffff)


linux = Path("build/linux-probe.bin").read_bytes()
hosted = Path("build/hosted-probe.bin").read_bytes()
stubs = (len(linux) + 7) & ~7
service = stubs + 11*16
sites = 0
leaf = False
if not linux or len(hosted) <= service:
    raise SystemExit("Missing fixture or service")
for offset in range(0, len(linux), 4):
    original = linux[offset:offset+4]
    expected = original
    if original == struct.pack("<I", 0xd4000001):  # svc #0 in this fixture
        stub = stubs + 16*sites
        expected = struct.pack("<I", branch(offset, stub))
        # Save LR, call shared service, restore LR, resume at next instruction.
        sequence = struct.pack("<4I", 0xf81f0ffe, branch(stub+4, service, True),
                               0xf84107fe, branch(stub+12, offset+4))
        if hosted[stub:stub+16] != sequence:
            raise SystemExit(f"Wrong call or resume path at stub {sites}")
        sites += 1
        leaf |= linux[offset+4:offset+8] == struct.pack("<I", 0xd65f03c0)
    if hosted[offset:offset+len(expected)] != expected:
        raise SystemExit(f"Unexpected ARM64 fixture difference at {offset:#x}")
if sites != 11 or not leaf:
    raise SystemExit("Unexpected call count or missing leaf return")
print(f"PASS {len(linux)}-byte body matches except for {sites} SVC sites, all resume paths verified")
