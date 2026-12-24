"""Compare the original ELF text with the built-in Mac fixture, including literals."""
from pathlib import Path
import struct

linux = Path("build/linux-probe.bin").read_bytes()
hosted = Path("build/hosted-probe.bin").read_bytes()
service = (len(linux) + 7) & ~7
sites = 0
if not linux or len(hosted) <= service:
    raise SystemExit("Missing fixture or service")
for offset in range(0, len(linux), 4):
    original = linux[offset:offset+4]
    expected = original
    if original == struct.pack("<I", 0xd4000001):  # svc #0 in this fixture
        expected = struct.pack("<I", 0x94000000 | ((service-offset)//4))  # bl service
        sites += 1
    if hosted[offset:offset+len(expected)] != expected:
        raise SystemExit(f"Unexpected ARM64 fixture difference at {offset:#x}")
if sites != 11:
    raise SystemExit("Unexpected call count")
print(f"PASS {len(linux)}-byte probe body matches except for {sites} SVC to BL sites")
