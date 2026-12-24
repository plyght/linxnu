import json
import sys
from pathlib import Path

from distro import Image, PAGE, digest, emit_images, index_registers, require, rounded

PROGRAMS = {
    "cat": ("0d5a5dd543ed8d31220320eb513e4680ab303e48cb22a5edbf27a5a91561a71e", 42),
    "dash": ("367967c823a0c391e5049b15a67c6a0a629c88b9b6dcdca75ef13ac9d65334b1", 0),
    "echo": ("7d6a11b0739e83183bd01147b3e7e196ad99c24b4c282bab820d57314942b6e4", 42),
    "ld": ("8839358cf3489b3399256c8ad6daff5147e61023cc3dd584966dfb3eb1928035", 12),
    "libc": ("8ca3645e66bacafe8f1f0d3a1919ec2b1f3931ec99015beec432a88ec5a4704e", 296),
    "true": ("c5884f055e6a99450a4712bc03cc6551f8e28c80c81a3787174e78737860c530", 42),
    "uname": ("d2be7afa7502647bb7efdd9ac226adb25844aa6a439e2dbacd34ec998aac4a14", 42),
}
INDEX = "bb499acc564db232aabc582184293ebb5cf0728d1e2ea172770a6cbc8a97b0cf"


def emit(name, linux, out):
    data = Path("build/glibc-index.json").read_bytes()
    digest(data, INDEX, "x18 index")
    index = json.loads(data)
    app, loader, libc = (Image(n, linux, index[n], PROGRAMS, "glibc") for n in (name, "ld", "libc"))
    displacement = libc.rw[3] - libc.base
    require(libc.rw[2] % PAGE == displacement, "unaligned libc data")
    file_end = rounded(displacement + libc.rw[5])
    memory_end = displacement + libc.rw[6]
    require(file_end < memory_end, "expected libc BSS pages")
    emit_images((app, loader, libc), out)
    print(".section .rodata" if linux else ".section __TEXT,__const", file=out)
    print(".p2align 3\n.globl _glibc_layout\n_glibc_layout:", file=out)
    layout = len(libc.image), rounded(libc.rx[5]), libc.rw[2] - displacement, file_end, memory_end
    print(".quad " + ",".join(map(str, layout)), file=out)
    print(f'.globl _glibc_program\n_glibc_program:\n.asciz "/usr/bin/{name}"', file=out)


if __name__ == "__main__":
    require(len(sys.argv) in (3, 4) and sys.argv[3:] in ([], ["--linux"]), "invalid arguments")
    if sys.argv[1] == "--index":
        Path(sys.argv[2]).write_bytes(index_registers(PROGRAMS, "glibc", INDEX))
        raise SystemExit(0)
    require(sys.argv[1] in PROGRAMS and sys.argv[1] not in ("ld", "libc"), "unsupported program")
    with open(sys.argv[2], "w") as out:
        emit(sys.argv[1], "--linux" in sys.argv[3:], out)
