import hashlib

from egl_client import export, symbols

LIBRARY = "libfm.so.4"
FINGERPRINT = "986e6f33ef6bbc6c5dc926891b9cd5f0ed3ed0613c111523d903aef8b83a623c"
FUNCTIONS = {
    "libgio-2.0.so.0": ("g_app_info_get_commandline", "g_file_get_path"),
    "libglib-2.0.so.0": ("g_free",),
}


def prepare(objects, programs):
    images = {obj.elf.name: obj for obj in objects}
    fm = images.get(LIBRARY)
    if not fm or hashlib.sha256(fm.elf.data).hexdigest() != FINGERPRINT:
        return False
    graphs = [{objects[i].elf.name for i in record[4:4 + record[0]]} for record in programs]
    if any(LIBRARY in graph and not FUNCTIONS.keys() <= graph for graph in graphs):
        return False
    sites = [address for name, defined, address in symbols(fm) if defined and name == "fm_app_info_launch"]
    if sites != [0x188a4]:
        return False
    pc, = sites
    if pc + 4 >= fm.rx[5] or pc in fm.refs or fm.at("I", pc)[0] != 0xd10203ff:
        return False
    for library, names in FUNCTIONS.items():
        export(images[library], {name: "fm_" + name for name in names})
    target = "_lx_fm_launch"
    fm.adapt_site(pc, [fm.page(16, target), "add x16,x16," + fm.low(target), "br x16",
                       ".globl _lx_fm_original", "_lx_fm_original:", ".long 0xd10203ff"])
    return True
