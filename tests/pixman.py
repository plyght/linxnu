import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
import desktop
from elf import load, require


def main():
    path = Path("usr/lib/libpixman-1.so.0")
    file = desktop.ROOT / path
    elf = load(file, desktop.ELFS[path], desktop.ROOT, desktop.ELFS)
    index = json.loads(desktop.INDEX_PATH.read_bytes())[path.name]
    frames = desktop.pixman_frames(elf.data, set(index[0]))
    listing = subprocess.check_output(["aarch64-linux-gnu-objdump", "-d", file], text=True)
    stack = {int(m[1], 16) for m in re.finditer(r"^\s*([0-9a-f]+):\s+[0-9a-f]+\s+[^\n]*\bsp\b",
                                              listing, re.MULTILINE)}
    for pc, end in frames:
        require(pc in stack and end in stack and not any(pc < p < end for p in stack),
                "Pixman uses stack-relative access inside an adjusted frame")
    for linux in (True, False):
        image = desktop.DesktopImage(elf, 2, linux, index, Path("build"))
        for pc, end in frames:
            require(image.refs.get(pc) == (4, "sub sp,sp,#240") and end not in image.refs,
                    "missing stack alignment or altered frame-pointer restore")
    corrupt = bytearray(elf.data)
    corrupt[frames[0][0] + 36] ^= 1
    try:
        desktop.pixman_frames(corrupt, set(index[0]))
    except ValueError:
        pass
    else:
        raise ValueError("Accepted changed Pixman save instruction")
    print("PASS 44 frame-pointer-relative Pixman routines keep SP aligned for ARM64 register adapters")


if __name__ == "__main__":
    main()
