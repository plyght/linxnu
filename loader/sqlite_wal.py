import hashlib

SITES = {
    "libsqlite3.so.0": ("de5e459b7bbffb2f55ec1d95af13fdce766ba4e6e4d812e4690a568ebc2b5ea8", 0x8a5e8),
    "sqlite3": ("927efb943b845e81c609e7707b621de764039a12c4e9c45c09d09c8e869dd068", 0xd9f28),
}
UNIX_SHM_MAP = (0xf9410f26, 0x7100001f, 0x52800023, 0xaa1703e1, 0x1a830302, 0xd2800000, 0xd63f00c0)


def prepare(objects):
    candidates = [obj for obj in objects if obj.elf.name in SITES]
    adapted = False
    for name, (digest, pc) in SITES.items():
        matches = [obj for obj in candidates if obj.elf.name == name]
        if len(matches) != 1 or hashlib.sha256(matches[0].elf.data).hexdigest() != digest:
            continue
        image = matches[0]
        if (pc + 8 > image.rx[5] or any(site in image.refs for site in range(pc - 20, pc + 8, 4)) or
                image.at("7I", pc - 20) != UNIX_SHM_MAP):
            continue
        image.adapt_site(pc, ["mov x0,#0", "orr w3,w3,#0x10000000"])
        adapted = True
    return adapted
