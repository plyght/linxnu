import copy
import struct

from elf import require
import gtk_egl

LINKED_VULKAN = {
    "weston-simple-vulkan": frozenset("""
        vkAcquireNextImageKHR vkAllocateCommandBuffers vkAllocateDescriptorSets vkAllocateMemory
        vkBeginCommandBuffer vkBindBufferMemory vkCmdBeginRenderPass vkCmdBindDescriptorSets vkCmdBindPipeline
        vkCmdBindVertexBuffers vkCmdDraw vkCmdEndRenderPass vkCmdSetScissor vkCmdSetViewport vkCreateBuffer
        vkCreateCommandPool vkCreateDescriptorPool vkCreateDescriptorSetLayout vkCreateDevice vkCreateFence
        vkCreateFramebuffer vkCreateGraphicsPipelines vkCreateImageView vkCreateInstance vkCreatePipelineLayout
        vkCreateRenderPass vkCreateSemaphore vkCreateShaderModule vkCreateSwapchainKHR vkDestroyBuffer
        vkDestroyCommandPool vkDestroyDescriptorPool vkDestroyDescriptorSetLayout vkDestroyDevice vkDestroyFence
        vkDestroyFramebuffer vkDestroyImageView vkDestroyInstance vkDestroyPipeline vkDestroyPipelineLayout
        vkDestroyRenderPass vkDestroySemaphore vkDestroyShaderModule vkDestroySurfaceKHR vkDestroySwapchainKHR
        vkDeviceWaitIdle vkEndCommandBuffer vkEnumerateDeviceExtensionProperties
        vkEnumerateInstanceExtensionProperties vkEnumeratePhysicalDevices vkFreeCommandBuffers vkFreeMemory
        vkGetBufferMemoryRequirements vkGetDeviceQueue vkGetInstanceProcAddr vkGetPhysicalDeviceMemoryProperties
        vkGetPhysicalDeviceProperties vkGetPhysicalDeviceQueueFamilyProperties
        vkGetPhysicalDeviceSurfaceCapabilitiesKHR vkGetPhysicalDeviceSurfaceFormatsKHR
        vkGetPhysicalDeviceSurfacePresentModesKHR vkGetPhysicalDeviceSurfaceSupportKHR vkGetSwapchainImagesKHR
        vkMapMemory vkQueuePresentKHR vkQueueSubmit vkResetFences vkUnmapMemory vkUpdateDescriptorSets
        vkWaitForFences
    """.split()),
}
VULKAN_CLIENTS = ("vkcube", "vulkaninfo", *LINKED_VULKAN)
VULKAN_LOADER = "libvulkan.so.1"
WAYLAND_CLIENT = "libwayland-client.so.0"
WAYLAND_VULKAN_IMPORTS = LINKED_VULKAN["weston-simple-vulkan"] | frozenset("""
    vkBindImageMemory vkCmdPushConstants vkCmdUpdateBuffer vkCreateImage vkDestroyImage
    vkGetDeviceQueue2 vkGetImageMemoryRequirements vkGetPhysicalDeviceFormatProperties
    vkGetDeviceProcAddr vkCreateWaylandSurfaceKHR vkGetPhysicalDeviceWaylandPresentationSupportKHR
""".split())


def linked_vulkan(elf):
    return VULKAN_LOADER in elf.needed and WAYLAND_CLIENT in elf.needed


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


def check_programs(objects, records, *, gtk_gl=False):
    scratch = []
    for obj in objects:
        if obj.elf.name in ("libc.so.6", WAYLAND_CLIENT, "libEGL.so.1", "libGLESv2.so.2", VULKAN_LOADER, gtk_egl.EPOXY):
            obj = copy.copy(obj)
            obj.refs = obj.refs.copy()
            obj.labels = {}
            obj.adapt = []
        scratch.append(obj)
    mask, _ = programs(scratch, records, gtk_gl=gtk_gl)
    return 3 in mask


def vulkan_imports(graph, initial):
    app = graph[0]
    libraries = {obj.elf.name for obj in graph[1:]}
    require({VULKAN_LOADER, WAYLAND_CLIENT, "libc.so.6"} <= libraries, "missing Vulkan client dependencies")
    imports = {name for name, section, _ in symbols(app) if not section}
    linked = {name for name in imports if name.startswith("vk")}
    if linked_vulkan(app.elf):
        require(initial == len(graph) and "vkGetInstanceProcAddr" in linked and linked <= WAYLAND_VULKAN_IMPORTS,
                "unsupported linked Wayland Vulkan interface")
        if app.elf.name in LINKED_VULKAN:
            require(linked == LINKED_VULKAN[app.elf.name], "unexpected linked Vulkan interface")
        return linked
    require(2 <= initial < len(graph) and graph[initial].elf.name == VULKAN_LOADER and
            not linked and {"dlopen", "dlsym"} <= imports, "unexpected dynamic Vulkan interface")
    return {"vkGetInstanceProcAddr"}


def programs(objects, records, *, gtk_gl=False):
    clients = []
    vulkan = set()
    mask = []
    for record in records:
        graph = [objects[i] for i in record[4:4 + record[0]]]
        active = needs_egl(obj.elf for obj in graph)
        if graph[0].elf.name in VULKAN_CLIENTS or linked_vulkan(graph[0].elf):
            require(not active, "unexpected EGL dependencies for Vulkan client")
            vulkan.update(vulkan_imports(graph, record[-1]))
            mask.append(2)
            continue
        if gtk_gl is not False and not active and gtk_egl.eligible(obj.elf for obj in graph):
            mask.append(3)
            continue
        mask.append(int(active))
        if active:
            clients.append(graph[0])
    require(not gtk_gl or 3 in mask, "no selected app uses the supported GTK 4 Wayland libraries")
    if not any(mask):
        return mask, []
    images = {obj.elf.name: obj for obj in objects}
    require("libc.so.6" in images, "missing EGL C runtime")
    bootstrap(images)
    slots = bind(images, clients, ("libEGL.so.1", "libGLESv2.so.2")) if clients else []
    if vulkan:
        export(images["libc.so.6"], {"__cxa_atexit": "guest_cxa_atexit"})
        export(images[WAYLAND_CLIENT], {"wl_display_dispatch_queue_timeout": "wl_dispatch_timeout"})
        dispatch(images, (VULKAN_LOADER,), vulkan, slots)
    if 3 in mask:
        gtk_egl.prepare(images, slots)
    return mask, slots


def names(out, slots):
    print(".p2align 3\n.globl _lx_egl_count\n_lx_egl_count:\n.quad", len(slots), file=out)
    print(".globl _lx_egl_names\n_lx_egl_names:", file=out)
    for name in slots:
        print(f'.asciz "{name}"', file=out)
    print(".byte 0", file=out)
