import hashlib

from egl_client import export, symbols

LIBRARY = "libfm.so.4"
FINGERPRINT = "986e6f33ef6bbc6c5dc926891b9cd5f0ed3ed0613c111523d903aef8b83a623c"
NAUTILUS = "7bf0669bfd952ce36924f4cf4f4956d62c3c71174164d1d6ee1df2c2cc9f4629"
FUNCTIONS = {
    "libgio-2.0.so.0": ("g_app_info_get_commandline", "g_app_info_get_id", "g_file_get_path"),
    "libglib-2.0.so.0": ("g_free",),
}


def libfm(fm, graphs):
    if not fm or hashlib.sha256(fm.elf.data).hexdigest() != FINGERPRINT:
        return False
    if any(LIBRARY in graph and not FUNCTIONS.keys() <= graph for graph in graphs):
        return False
    sites = [address for name, defined, address in symbols(fm) if defined and name == "fm_app_info_launch"]
    if sites != [0x188a4]:
        return False
    pc, = sites
    if pc + 4 >= fm.rx[5] or pc in fm.refs or fm.at("I", pc)[0] != 0xd10203ff:
        return False
    target = "_lx_fm_launch"
    fm.adapt_site(pc, [fm.page(16, target), "add x16,x16," + fm.low(target), "br x16",
                       ".globl _lx_fm_original", "_lx_fm_original:", ".long 0xd10203ff"])
    return True


def nautilus(app, graphs):
    if not app or hashlib.sha256(app.elf.data).hexdigest() != NAUTILUS:
        return False
    if any("nautilus" in graph and not FUNCTIONS.keys() <= graph for graph in graphs):
        return False
    pc = 0x85648
    if (pc + 8 > app.rx[5] or pc in app.refs or
            app.at("3I", pc - 4) != (0xd00009a4, 0xf9475084, 0xd63f0080)):
        return False
    target = "_lx_nautilus_launch"
    app.adapt_site(pc, [app.page(4, target), "add x4,x4," + app.low(target)])
    return True


def prepare(objects, programs):
    images = {obj.elf.name: obj for obj in objects}
    graphs = [{objects[i].elf.name for i in record[4:4 + record[0]]} for record in programs]
    selected = []
    if libfm(images.get(LIBRARY), graphs):
        selected.append("file manager")
    if nautilus(images.get("nautilus"), graphs):
        export(images["libgio-2.0.so.0"], {"g_app_info_launch": "nautilus_original"})
        selected.append("Nautilus")
    if selected:
        for library, names in FUNCTIONS.items():
            export(images[library], {name: "fm_" + name for name in names})
    return selected
