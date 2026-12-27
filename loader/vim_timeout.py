import hashlib
import struct

from egl_client import symbols

DIGEST = "0b6c7cc7f933d94407a2a4c16ecf836a89808b297f59b989c5f02ba17904e9dc"
SITES = {
    "start_timeout": (0x25aa80, (0xd10243ff,)),
    "stop_timeout": (0x25a9c8, (0xb0001684, 0x9113c080)),
    "delete_timer": (0x25ac20, (0xb0001681, 0x9113c021)),
}
RELOCATIONS = {0x4ea3d8: 0x25a9c8, 0x4ee890: 0x25aa80}


def prepare(objects, programs):
    candidates = [obj for obj in objects if obj.elf.name == "vim"]
    if len(candidates) != 1 or hashlib.sha256(candidates[0].elf.data).hexdigest() != DIGEST:
        return False
    image = candidates[0]
    if not any(image is objects[record[4]] for record in programs):
        return False
    entries = sorted((name, section, addr) for name, section, addr in symbols(image) if name in SITES)
    if entries != sorted((name, 12, entry) for name, (entry, _) in SITES.items()):
        return False
    table = image.read(image.sections[".rela.dyn"])
    relocs = sorted((slot, kind, addr) for slot, kind, addr in struct.iter_unpack("<QQq", table)
                    if slot in RELOCATIONS)
    if relocs != sorted((slot, 1027, addr) for slot, addr in RELOCATIONS.items()):
        return False
    sites = []
    for name, (entry, words) in SITES.items():
        pc = entry + 4 * (len(words) - 1)
        if pc + 4 > image.rx[5] or pc in image.refs or image.at(f"{len(words)}I", entry) != words:
            return False
        if pc != entry and image.refs.get(entry) != (4, image.page(words[0] & 31, image.data, 0x5f000)):
            return False
        sites.append((pc, "_lx_vim_" + name))
    for pc, target in sites:
        image.adapt_site(pc, [image.page(16, target), "add x16,x16," + image.low(target), "br x16"])
    return True
