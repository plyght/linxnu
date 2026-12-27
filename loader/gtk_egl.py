import hashlib
import struct

from elf import require

GTK = "libgtk-4.so.1"
EPOXY = "libepoxy.so.0"
BUILDS = {
    GTK: "888488c7eafe27232f0b407d41fd1fdb36fcc032f0260b0b14089b8854482a41",
    EPOXY: "3e96fcda5f5843be7fcca2ba5aeac6fa09d73429a23baabf02d45af7b2d21ebc",
    "libwayland-egl.so.1": "40f8c72ba7675193d014946dcee8da6f33b904667c22e1fefe8ca3cfc0d3dc4f",
    "libwayland-client.so.0": "ccae8b4a09ec07ce893cf276697bab766d7e406efe4c42e0149680c755b96437",
}
OPTIONAL = frozenset("""
    eglCreateImageKHR eglDestroyImageKHR glBufferStorage glDebugMessageCallback glDeleteMemoryObjectsEXT
    glDeleteSemaphoresEXT glDrawArraysInstancedBaseInstance glEGLImageTargetTexture2DOES
    glGetFramebufferParameteriv glGetTexLevelParameteriv glObjectLabel glPopDebugGroupKHR
    glPushDebugGroupKHR glWaitSemaphoreEXT
""".split())
UNAVAILABLE = frozenset("""
    glGetTexImage eglExportDMABUFImageMESA eglExportDMABUFImageQueryMESA eglQueryDeviceStringEXT
    eglQueryDisplayAttribEXT eglQueryDmaBufFormatsEXT eglQueryDmaBufModifiersEXT
""".split())
PROBES = {
    "epoxy_has_egl": (8, 0xa9bf7bfd, 1),
    "epoxy_has_glx": (0, 0xd100c3ff, 0),
    "epoxy_has_glx_extension": (0, 0xa9be7bfd, 0),
    "epoxy_glx_version": (0, 0xd10143ff, 0),
    "epoxy_is_desktop_gl": (0, 0xa9be7bfd, 0),
}


def eligible(graph):
    libraries = [elf for elf in graph if elf.name in BUILDS]
    return (len(libraries) == len(BUILDS) and {elf.name for elf in libraries} == BUILDS.keys() and
            all(hashlib.sha256(elf.data).hexdigest() == BUILDS[elf.name] for elf in libraries))


def slot_name(name, slots):
    if name.startswith("glX") or name in UNAVAILABLE:
        return "gtkUnavailable"
    if name in OPTIONAL and name not in slots:
        return "gtk_optional_" + name
    return name


def prepare(images, slots):
    from egl_client import symbols
    require(eligible(obj.elf for obj in images.values()), "unsupported GTK EGL libraries")
    gtk, epoxy = images[GTK], images[EPOXY]
    imports = {name for name, section, _ in symbols(gtk) if not section and name.startswith("epoxy_")}
    pointers = {name for name in imports if name.startswith(("epoxy_egl", "epoxy_gl")) and
                name not in ("epoxy_gl_version", "epoxy_egl_version", "epoxy_glx_version")}
    pointers.update(("epoxy_eglGetCurrentDisplay", "epoxy_eglQueryContext"))
    exports = {name: addr for name, section, addr in symbols(epoxy) if section}
    require(len(pointers) == 139 and pointers | PROBES.keys() <= exports.keys(), "unexpected GTK EGL imports")
    relative = {target: pc for target, info, pc in struct.iter_unpack("<QQq", epoxy.read(epoxy.sections[".rela.dyn"]))
                if info == 1027}
    planned = list(slots)
    sites = {}
    for symbol in sorted(pointers):
        pc = relative.get(exports[symbol], 0)
        require(0 < pc < epoxy.rx[5] - 4 and pc not in sites and pc not in epoxy.refs and
                epoxy.at("I", pc)[0] in (0xa9ba7bfd, 0xa9bb7bfd, 0xa9bc7bfd, 0xa9bd7bfd, 0xa9be7bfd),
                "unexpected libepoxy resolver for " + symbol)
        name = slot_name(symbol[6:], planned)
        if name not in planned:
            planned.append(name)
        sites[pc] = [epoxy.page(16, "_lx_egl_slots"), "add x16,x16," + epoxy.low("_lx_egl_slots"),
                     f"ldr x16,[x16,#{8 * planned.index(name)}]", "br x16"]
    require(len(planned) <= 256, "too many graphics dispatch entries for GTK")
    for symbol, (offset, opcode, answer) in PROBES.items():
        pc = exports[symbol] + offset
        require(0 < pc < epoxy.rx[5] - 4 and pc not in sites and pc not in epoxy.refs and
                epoxy.at("I", pc)[0] == opcode, "unexpected libepoxy probe " + symbol)
        sites[pc] = [f"mov w0,#{answer}", "ret"]
    for pc, body in sites.items():
        original = f"Lepoxy_{epoxy.name}_{pc}"
        epoxy.adapt_site(pc, [epoxy.page(16, "_lx_gtk_active"), f"ldr w16,[x16,{epoxy.low('_lx_gtk_active')}]",
                              "cbz w16," + original, *body, original + ":", f".long {epoxy.at('I', pc)[0]:#x}"])
    slots[:] = planned
