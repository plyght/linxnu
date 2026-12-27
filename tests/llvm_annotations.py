import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
import fetch
import plan
from catalog import ELFS, PACKAGES, ROOT
from desktop import LiteralImage
from elf import Elf, load, require

COREUTILS = "core/coreutils-9.12-3-aarch64.pkg.tar.xz"
COMMANDS = ("date", "head", "printf", "seq", "sort", "wc")
EXPECTED = "31feca39c66b59d71654eff8786e5d67a6427680b3e8fa6caf33c5f7eff5a59b"


def check_stream(image, expected):
    command = [*plan.llvm_objdump(), "-dz", "-M", "no-aliases", "-"]
    output = subprocess.check_output(command, input=image.data)
    spaced = re.sub(rb"(?m)^([ \t]*[0-9a-f]+:\s+)([0-9a-f]{8})(?=\s)",
                    lambda m: m[1] + int(m[2], 16).to_bytes(4, "little").hex(" ").encode(), output)
    lines = spaced.splitlines()
    require(list(plan.read_annotations(image, lines)) == expected, "little-endian instruction bytes changed the plan")
    changed = bytearray(image.data)
    changed[image.sections[".text"][4]] ^= 1
    unknown = re.sub(rb"(?m)^([ \t]*[0-9a-f]+:\s+(?:[0-9a-f]{2}\s+){4}).*$",
                     rb"\g<1><unknown>", spaced, count=1)
    require(unknown != spaced, "missing disassembled instructions")
    for source, rows in ((Elf(image.name, bytes(changed)), lines), (image, lines[:len(lines) // 2]),
                         (image, lines + lines), (Elf("libnettle.so.9", image.data), unknown.splitlines())):
        try:
            plan.read_annotations(source, rows)
        except ValueError:
            continue
        raise ValueError("accepted mismatched, incomplete or repeated disassembly")


def extra_commands():
    with tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp:
        work = Path(tmp).resolve()
        for package in (fetch.KEYRING, COREUTILS):
            digest, signature, *_ = PACKAGES[package]
            path = fetch.CACHE / Path(package).name
            require(path.is_file() and Path(str(path) + ".sig").is_file(), "missing cached Arch package")
            data = fetch.download(work, package, digest)
            fetch.verify(work, package, data, fetch.download(work, package + ".sig", signature))
    commands = fetch.members(data, ["usr/bin/" + name for name in COMMANDS])
    result = {}
    for path, data in commands.items():
        image = Elf(Path(path).name, data)
        result[image.name] = plan.annotations(image)
        plan.LinkedImage(image, 0, False, result[image.name])
    encoded = json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
    fetch.checked(encoded, EXPECTED, "GNU coreutils annotations")


def check_literals(image):
    start = image.sections[".text"][3]
    for first, end in ((start - 4, start), (start, start), (start, start + 3),
                       (start, start + image.sections[".text"][5] + 4)):
        try:
            LiteralImage(image, 0, True, ("", ((first, end),)))
        except ValueError as error:
            require("invalid inline data range" in str(error), "incorrect inline data rejection")
        else:
            raise ValueError("accepted invalid inline data range")
    try:
        LiteralImage(image, 0, True, ("0" * 64, ((start, start + 4),)))
    except ValueError as error:
        require("operand index" in str(error), "incorrect operand verification failure")
    else:
        raise ValueError("accepted unverified disassembly")


def run():
    require(plan.llvm_objdump(), "Need llvm-objdump on PATH")
    index = json.loads(fetch.checked(plan.INDEX_PATH.read_bytes(), plan.INDEX, "Arch operand index"))
    for path, digest in ELFS.items():
        image = load(ROOT / path, digest)
        expected = index[image.name]
        require(list(plan.annotations(image)) == expected, "LLVM annotations differ for " + image.name)
        if image.name == "cat":
            check_stream(image, expected)
            check_literals(image)
    extra_commands()
    print(f"PASS LLVM matched GNU for {len(ELFS)} Arch images and {len(COMMANDS)} extra coreutils")


if __name__ == "__main__":
    run()
