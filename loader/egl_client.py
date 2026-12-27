import copy
import struct

from elf import require


def symbols(image):
    table = image.read(image.sections[".dynsym"])
    names = image.read(image.sections[".dynstr"])
    for pos, _, _, section, addr, _ in struct.iter_unpack("<IBBHQQ", table):
        yield names[pos:names.index(0, pos)].decode(), section, addr


def export(image, aliases):
    for name, section, addr in symbols(image):
        if not section or name not in aliases:
            continue
        require(0 < addr < image.rx[5], "unexpected Wayland client export")
        label = "_lx_" + aliases.pop(name)
        image.labels.setdefault(addr, []).extend([".globl " + label, label + ":"])
    require(not aliases, "missing Wayland client export")


def bootstrap(images):
    from winit_plan import CLIENT, render
    render.export_client(images[CLIENT.name])
    export(images["libc.so.6"], {name: "guest_" + name for name in
                                ("memfd_create", "fcntl", "ftruncate", "mmap", "munmap", "close")})


def bind(images, objects, libraries):
    imports = {name for image in objects for name, section, _ in symbols(image)
               if not section and (name.startswith("egl") or
                                   (name.startswith("gl") and len(name) > 2 and name[2].isupper()))}
    slots = []
    for library in libraries:
        image = images[library]
        for name, section, addr in symbols(image):
            if not section or name not in imports:
                continue
            if image.at("I", addr)[0] == 0xd503245f:
                addr += 4
            require(0 < addr < image.rx[5] and addr not in image.refs and name not in slots and
                    name.isascii() and name.isalnum(), "unexpected GL dispatch entry")
            image.adapt_site(addr, [image.page(16, "_lx_egl_slots"), "add x16,x16," + image.low("_lx_egl_slots"),
                                    f"ldr x16,[x16,#{8 * len(slots)}]", "br x16"])
            slots.append(name)
    require(set(slots) == imports and 0 < len(slots) <= 256, "unexpected OpenGL imports")
    return slots


def needs_egl(images):
    required = {"libEGL.so.1", "libGLESv2.so.2", "libwayland-client.so.0", "libwayland-egl.so.1"}
    return required <= {image.name for image in images}


def check_programs(objects, records):
    scratch = []
    for obj in objects:
        if obj.elf.name in ("libc.so.6", "libwayland-client.so.0", "libEGL.so.1", "libGLESv2.so.2"):
            obj = copy.copy(obj)
            obj.refs = obj.refs.copy()
            obj.labels = {}
            obj.adapt = []
        scratch.append(obj)
    require(any(obj.elf.name == "libc.so.6" for obj in objects), "missing EGL C runtime")
    programs(scratch, records)


def programs(objects, records):
    clients = []
    mask = []
    for record in records:
        graph = [objects[i] for i in record[4:4 + record[0]]]
        active = needs_egl(obj.elf for obj in graph)
        mask.append(int(active))
        if active:
            clients.append(graph[0])
    if not clients:
        return mask, []
    images = {obj.elf.name: obj for obj in objects}
    bootstrap(images)
    return mask, bind(images, clients, ("libEGL.so.1", "libGLESv2.so.2"))


def names(out, slots):
    print(".p2align 3\n.globl _lx_egl_count\n_lx_egl_count:\n.quad", len(slots), file=out)
    print(".globl _lx_egl_names\n_lx_egl_names:", file=out)
    for name in slots:
        print(f'.asciz "{name}"', file=out)
    print(".byte 0", file=out)
