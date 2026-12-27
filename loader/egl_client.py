import copy
import struct

from elf import require

VULKAN_CLIENTS = ("vkcube", "vulkaninfo")
VULKAN_LOADER = "libvulkan.so.1"
WAYLAND_CLIENT = "libwayland-client.so.0"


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
    dispatch(images, libraries, imports, slots)
    return slots


def dispatch(images, libraries, imports, slots):
    start = len(slots)
    for library in libraries:
        image = images[library]
        for name, section, addr in symbols(image):
            if not section or name not in imports:
                continue
            if image.at("I", addr)[0] == 0xd503245f:
                addr += 4
            require(0 < addr < image.rx[5] and addr not in image.refs and name not in slots and
                    name.isascii() and name.isalnum(), "unexpected graphics dispatch entry")
            image.adapt_site(addr, [image.page(16, "_lx_egl_slots"), "add x16,x16," + image.low("_lx_egl_slots"),
                                    f"ldr x16,[x16,#{8 * len(slots)}]", "br x16"])
            slots.append(name)
    require(set(slots[start:]) == imports and start < len(slots) <= 256, "unexpected graphics imports")


def needs_egl(images):
    required = {"libEGL.so.1", "libGLESv2.so.2", WAYLAND_CLIENT, "libwayland-egl.so.1"}
    return required <= {image.name for image in images}


def check_programs(objects, records):
    scratch = []
    for obj in objects:
        if obj.elf.name in ("libc.so.6", WAYLAND_CLIENT, "libEGL.so.1", "libGLESv2.so.2", VULKAN_LOADER):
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
        if graph[0].elf.name in VULKAN_CLIENTS and record[-1] < len(graph):
            imports = {name for name, section, _ in symbols(graph[0]) if not section}
            require(not active and graph[record[-1]].elf.name == VULKAN_LOADER and
                    {WAYLAND_CLIENT, "libc.so.6"} <= {obj.elf.name for obj in graph} and
                    {"dlopen", "dlsym"} <= imports, "unexpected Vulkan client dependencies")
            mask.append(2)
            continue
        mask.append(int(active))
        if active:
            clients.append(graph[0])
    if not any(mask):
        return mask, []
    images = {obj.elf.name: obj for obj in objects}
    bootstrap(images)
    slots = bind(images, clients, ("libEGL.so.1", "libGLESv2.so.2")) if clients else []
    if 2 in mask:
        export(images[WAYLAND_CLIENT], {"wl_display_dispatch_queue_timeout": "wl_dispatch_timeout"})
        dispatch(images, (VULKAN_LOADER,), {"vkGetInstanceProcAddr"}, slots)
    return mask, slots


def names(out, slots):
    print(".p2align 3\n.globl _lx_egl_count\n_lx_egl_count:\n.quad", len(slots), file=out)
    print(".globl _lx_egl_names\n_lx_egl_names:", file=out)
    for name in slots:
        print(f'.asciz "{name}"', file=out)
    print(".byte 0", file=out)
