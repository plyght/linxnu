import hashlib
import struct

from egl_client import export, symbols

ALSA = "libasound.so.2"
DIGEST = "5ab60457a31f4f47ff5bfa9d6541631828eb826e71bd49672949b4444b4ff92e"
FUNCTIONS = ("snd_pcm_ioplug_create", "snd_pcm_ioplug_delete", "snd_pcm_ioplug_set_param_list",
             "snd_pcm_ioplug_set_param_minmax", "snd_pcm_sw_params_get_boundary")


def supported(image):
    return image.elf.name == ALSA and hashlib.sha256(image.elf.data).hexdigest() == DIGEST


def rate_switch(image, pc):
    if pc != 0x7e640 or not supported(image) or image.at("I", pc)[0] != 0xd61f0240:
        return None
    table = image.read(image.sections[".rela.dyn"])
    entries = {slot: target for slot, kind, target in struct.iter_unpack("<QQq", table)
               if kind == 1027 and 0x11b8c0 <= slot < 0x11b9c0}
    if entries.keys() != set(range(0x11b8c0, 0x11b9c0, 8)):
        return None
    targets = sorted(set(entries.values()))
    if any(addr % 4 or not 0x7e648 <= addr <= 0x7e8e4 for addr in targets):
        return None
    page = pc & -4096
    code = ["stp x9,x10,[sp,#-16]!", image.page(9, "Lshadow"), f"ldr x9,[x9,{image.low('Lshadow')}]",
            image.page(10, image.text, page), "sub x9,x9,x10"]
    for addr in targets:
        label = f"Lrate_{image.name}_{addr}"
        code.extend([f"sub x10,x9,#{addr - page}", f"cbnz x10,{label}", "ldp x9,x10,[sp],#16",
                     f"b {image.text}+{addr}", label + ":"])
    return [*code, "brk #0"]


def prepare(objects, programs):
    candidates = [obj for obj in objects if obj.elf.name == ALSA]
    if len(candidates) != 1 or not supported(candidates[0]):
        return False
    image = candidates[0]
    if not any(image is objects[i] for record in programs for i in record[4:4 + record[0]]):
        return False
    sites = [addr for name, defined, addr in symbols(image) if defined and name == "snd_pcm_open"]
    pc = 0x5c580
    if sites != [pc] or pc in image.refs or image.at("I", pc)[0] != 0xd10143ff:
        return False
    export(image, {name: name for name in FUNCTIONS})
    target = "_lx_pcm_open"
    image.adapt_site(pc, [image.page(16, target), "add x16,x16," + image.low(target), "br x16"])
    return True
