import hashlib
import sys
from pathlib import Path


def prepare(root, large):
    files = [
        ("page-nommu.h", "cda32179dc2041da72faf68e43b8bbceb5985068d168113e0d1adc9b5db2e57a",
         b"#define PAGE_SHIFT\t12", b"#define PAGE_SHIFT\t14"),
        ("thread_info.h", "048640c800cb5534ffd4dddf41d055dd766acadedf1de1db9136601121abfd8a",
         b"(4096)", b"(16384)"),
    ]
    changes = {}
    for name, digest, original, updated in files:
        path = root / name
        data = path.read_bytes()
        if large and data.count(updated) == 1:
            data = data.replace(updated, original)
        if path.is_symlink() or hashlib.sha256(data).hexdigest() != digest or data.count(original) != 1:
            raise SystemExit(f"Unexpected header {path}, keep the 16 KiB Linux build separate")
        if large:
            changes[path] = data.replace(original, updated)
    for path, updated in changes.items():
        if path.read_bytes() != updated:
            path.write_bytes(updated)


if __name__ == "__main__":
    if sys.argv[1:] not in (["4k"], ["16k"]):
        raise SystemExit("Expected a page geometry")
    prepare(Path("arch/lkl/include/asm"), sys.argv[1] == "16k")
