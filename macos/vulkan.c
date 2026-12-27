#include "events.h"
#include "../wayland/egl.h"
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define VK_NO_PROTOTYPES
#include <vulkan/vulkan_core.h>
#include <vulkan/vulkan_wayland.h>

enum { MAX_EXTENSIONS = 512, MAX_BACK_BUFFERS = 16 };

extern int guest_cxa_atexit(void (*)(void *), void *, void *) __asm__("_lx_guest_cxa_atexit");
struct transfer {
    VkBuffer buffer;
    VkDeviceMemory memory;
    void *pixels;
};

static struct {
    void *library;
    PFN_vkGetInstanceProcAddr get;
    PFN_vkGetDeviceProcAddr device_proc;
    VkInstance instance;
    VkPhysicalDevice gpu;
    VkDevice device;
    VkQueue queue;
    uint32_t family;
    VkSurfaceKHR surface;
    struct wl_display *display;
    struct wl_surface *window;
    int wayland, failed, exit_registered, retired;
} api;

static struct {
    VkSwapchainKHR handle;
    VkExtent2D size;
    uint32_t count;
    VkImage images[MAX_BACK_BUFFERS];
    struct transfer slots[LX_SLOTS];
    VkCommandPool pool;
    VkCommandBuffer command;
    VkFence fence;
    unsigned frames;
} chain;

#define GLOBAL(name) ((PFN_vk##name)api.get(NULL, "vk" #name))
#define INSTANCE(name) ((PFN_vk##name)api.get(api.instance, "vk" #name))
#define DEVICE(name) ((PFN_vk##name)api.device_proc(api.device, "vk" #name))
#define CHECK(call) do { VkResult rc_ = (call); if (rc_ != VK_SUCCESS) return error(#call, rc_); } while (0)

static VkResult error(const char *op, VkResult result) {
    if (!api.failed) fprintf(stderr, "Vulkan %s failed (%d)\n", op, (int)result);
    api.failed = 1;
    return result;
}

static int has_extension(const char *const *names, uint32_t count, const char *name) {
    for (uint32_t i = 0; i < count; ++i)
        if (!strcmp(names[i], name)) return 1;
    return 0;
}

static VkResult extensions(const char *layer, uint32_t *count, VkExtensionProperties *out) {
    if (layer) return GLOBAL(EnumerateInstanceExtensionProperties)(layer, count, out);
    VkExtensionProperties all[MAX_EXTENSIONS];
    uint32_t n = MAX_EXTENSIONS, written = 0;
    CHECK(GLOBAL(EnumerateInstanceExtensionProperties)(NULL, &n, all));
    for (uint32_t i = 0; i < n; ++i) {
        const char *name = all[i].extensionName;
        if (!strcmp(name, VK_KHR_WAYLAND_SURFACE_EXTENSION_NAME) ||
            !strcmp(name, "VK_KHR_xcb_surface") || !strcmp(name, "VK_KHR_xlib_surface") ||
            !strcmp(name, "VK_EXT_metal_surface") || !strcmp(name, "VK_MVK_macos_surface")) continue;
        if (!strcmp(name, VK_EXT_HEADLESS_SURFACE_EXTENSION_NAME))
            all[i] = (VkExtensionProperties){VK_KHR_WAYLAND_SURFACE_EXTENSION_NAME,
                                             VK_KHR_WAYLAND_SURFACE_SPEC_VERSION};
        if (out && written == *count) return VK_INCOMPLETE;
        if (out) out[written] = all[i];
        ++written;
    }
    *count = written;
    return VK_SUCCESS;
}

static VkResult create_instance(const VkInstanceCreateInfo *info, const VkAllocationCallbacks *alloc,
                                VkInstance *result) {
    if (api.instance || !info || info->enabledExtensionCount > MAX_EXTENSIONS) return VK_ERROR_INITIALIZATION_FAILED;
    VkInstanceCreateInfo local = *info;
    const char *names[MAX_EXTENSIONS];
    local.ppEnabledExtensionNames = names;
    api.wayland = 0;
    for (uint32_t i = 0; i < local.enabledExtensionCount; ++i) {
        names[i] = info->ppEnabledExtensionNames[i];
        if (!strcmp(names[i], VK_KHR_WAYLAND_SURFACE_EXTENSION_NAME)) {
            names[i] = VK_EXT_HEADLESS_SURFACE_EXTENSION_NAME;
            api.wayland = 1;
        }
    }
    VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO};
    if (info->pApplicationInfo) app = *info->pApplicationInfo;
    if (api.wayland && app.apiVersion < VK_API_VERSION_1_1) {
        app.apiVersion = VK_API_VERSION_1_1;
        local.pApplicationInfo = &app;
    }
    CHECK(GLOBAL(CreateInstance)(&local, alloc, result));
    api.instance = *result;
    api.device_proc = INSTANCE(GetDeviceProcAddr);
    if (!api.device_proc || (api.wayland && !INSTANCE(CreateHeadlessSurfaceEXT))) {
        INSTANCE(DestroyInstance)(api.instance, alloc);
        api.instance = VK_NULL_HANDLE;
        return error("instance dispatch", VK_ERROR_EXTENSION_NOT_PRESENT);
    }
    return VK_SUCCESS;
}

static void destroy_instance(VkInstance instance, const VkAllocationCallbacks *alloc) {
    if (!instance) return;
    if (instance != api.instance || api.device || api.surface) {
        error("instance lifetime", VK_ERROR_INITIALIZATION_FAILED);
        return;
    }
    INSTANCE(DestroyInstance)(instance, alloc);
    api.instance = VK_NULL_HANDLE;
    api.device_proc = NULL;
    api.wayland = 0;
}

static VkResult create_surface(VkInstance instance, const VkWaylandSurfaceCreateInfoKHR *info,
                               const VkAllocationCallbacks *alloc, VkSurfaceKHR *result) {
    if (!api.wayland || api.surface || instance != api.instance || !info || !info->display || !info->surface ||
        info->flags || info->pNext) return VK_ERROR_INITIALIZATION_FAILED;
    VkHeadlessSurfaceCreateInfoEXT host = {.sType = VK_STRUCTURE_TYPE_HEADLESS_SURFACE_CREATE_INFO_EXT};
    CHECK(INSTANCE(CreateHeadlessSurfaceEXT)(instance, &host, alloc, result));
    api.surface = *result;
    api.display = info->display;
    api.window = info->surface;
    return VK_SUCCESS;
}

static void destroy_surface(VkInstance instance, VkSurfaceKHR surface, const VkAllocationCallbacks *alloc) {
    if (!surface) return;
    if (surface == api.surface) {
        if (chain.handle) {
            error("surface lifetime", VK_ERROR_INITIALIZATION_FAILED);
            return;
        }
        if (!lx_vulkan_close()) api.failed = 1;
        api.display = NULL;
        api.window = NULL;
        api.surface = VK_NULL_HANDLE;
    }
    INSTANCE(DestroySurfaceKHR)(instance, surface, alloc);
}

static VkBool32 wayland_support(VkPhysicalDevice gpu, uint32_t family, struct wl_display *display) {
    VkQueueFamilyProperties props[64];
    uint32_t count = 64;
    INSTANCE(GetPhysicalDeviceQueueFamilyProperties)(gpu, &count, props);
    return display && family < count && (props[family].queueFlags & VK_QUEUE_GRAPHICS_BIT);
}

static VkResult formats(VkPhysicalDevice gpu, VkSurfaceKHR surface, uint32_t *count, VkSurfaceFormatKHR *out) {
    if (surface != api.surface) return INSTANCE(GetPhysicalDeviceSurfaceFormatsKHR)(gpu, surface, count, out);
    VkSurfaceFormatKHR available[256];
    uint32_t n = 256;
    CHECK(INSTANCE(GetPhysicalDeviceSurfaceFormatsKHR)(gpu, surface, &n, available));
    const VkFormat supported[] = {VK_FORMAT_B8G8R8A8_UNORM, VK_FORMAT_B8G8R8A8_SRGB};
    uint32_t written = 0;
    for (unsigned j = 0; j < sizeof supported / sizeof *supported; ++j) {
        for (uint32_t i = 0; i < n; ++i) {
            if (available[i].format != supported[j] ||
                available[i].colorSpace != VK_COLOR_SPACE_SRGB_NONLINEAR_KHR) continue;
            if (out && written == *count) return VK_INCOMPLETE;
            if (out) out[written] = available[i];
            ++written;
            break;
        }
    }
    *count = written;
    return written ? VK_SUCCESS : error("BGRA display format", VK_ERROR_FORMAT_NOT_SUPPORTED);
}

static VkResult create_device(VkPhysicalDevice gpu, const VkDeviceCreateInfo *info,
                              const VkAllocationCallbacks *alloc, VkDevice *result) {
    if (!info || info->enabledExtensionCount > MAX_EXTENSIONS) return VK_ERROR_INITIALIZATION_FAILED;
    const char *names[MAX_EXTENSIONS + 2];
    VkDeviceCreateInfo local = *info;
    local.ppEnabledExtensionNames = names;
    uint32_t n = info->enabledExtensionCount;
    for (uint32_t i = 0; i < n; ++i) names[i] = info->ppEnabledExtensionNames[i];
    int present = api.wayland && has_extension(names, n, VK_KHR_SWAPCHAIN_EXTENSION_NAME);
    if (present && (api.device || info->queueCreateInfoCount != 1 ||
                    !info->pQueueCreateInfos[0].queueCount)) return VK_ERROR_INITIALIZATION_FAILED;
    VkExtensionProperties available[MAX_EXTENSIONS];
    uint32_t count = MAX_EXTENSIONS;
    CHECK(INSTANCE(EnumerateDeviceExtensionProperties)(gpu, NULL, &count, available));
    for (uint32_t i = 0; i < count; ++i) {
        const char *name = available[i].extensionName;
        if ((!strcmp(name, "VK_KHR_portability_subset") ||
             (present && !strcmp(name, VK_EXT_EXTERNAL_MEMORY_HOST_EXTENSION_NAME))) &&
            !has_extension(names, n, name)) names[n++] = name;
    }
    if (present && !has_extension(names, n, VK_EXT_EXTERNAL_MEMORY_HOST_EXTENSION_NAME))
        return error("shared host memory", VK_ERROR_EXTENSION_NOT_PRESENT);
    local.enabledExtensionCount = n;
    CHECK(INSTANCE(CreateDevice)(gpu, &local, alloc, result));
    if (present) {
        api.gpu = gpu;
        api.device = *result;
        api.family = info->pQueueCreateInfos[0].queueFamilyIndex;
        DEVICE(GetDeviceQueue)(api.device, api.family, 0, &api.queue);
        VkPhysicalDeviceProperties props;
        INSTANCE(GetPhysicalDeviceProperties)(gpu, &props);
        fprintf(stderr, "Vulkan rendering on %s\n", props.deviceName);
    }
    return VK_SUCCESS;
}

static void destroy_device(VkDevice device, const VkAllocationCallbacks *alloc) {
    if (!device) return;
    if (device == api.device) {
        if (chain.handle) {
            error("swapchain lifetime", VK_ERROR_INITIALIZATION_FAILED);
            return;
        }
        api.device = VK_NULL_HANDLE;
        api.gpu = VK_NULL_HANDLE;
        api.queue = VK_NULL_HANDLE;
    }
    INSTANCE(DestroyDevice)(device, alloc);
}

static void release_images(void) {
    if (chain.fence) DEVICE(DestroyFence)(api.device, chain.fence, NULL);
    if (chain.pool) DEVICE(DestroyCommandPool)(api.device, chain.pool, NULL);
    for (uint32_t i = 0; i < LX_SLOTS; ++i) {
        struct transfer *slot = &chain.slots[i];
        if (slot->buffer) DEVICE(DestroyBuffer)(api.device, slot->buffer, NULL);
        if (slot->memory) DEVICE(FreeMemory)(api.device, slot->memory, NULL);
    }
    if (chain.frames)
        fprintf(stderr, "Vulkan transferred %u frames into Wayland shared memory\n", chain.frames);
    memset(&chain, 0, sizeof chain);
}

static void retire_client(void *context) {
    (void)context;
    if (!chain.handle || api.failed || api.retired || !api.instance || !api.surface || !api.device) return;
    VkResult rc = DEVICE(DeviceWaitIdle)(api.device);
    if (rc != VK_SUCCESS) {
        error("wait at client exit", rc);
        return;
    }
    release_images();
    if (!lx_vulkan_close()) api.failed = 1;
    else api.retired = 1;
}

static VkResult prepare_images(void) {
    chain.count = MAX_BACK_BUFFERS;
    CHECK(DEVICE(GetSwapchainImagesKHR)(api.device, chain.handle, &chain.count, chain.images));
    if (!chain.count) return VK_ERROR_INITIALIZATION_FAILED;
    VkCommandPoolCreateInfo pool = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, .queueFamilyIndex = api.family,
        .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT
    };
    CHECK(DEVICE(CreateCommandPool)(api.device, &pool, NULL, &chain.pool));
    VkCommandBufferAllocateInfo command = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = chain.pool,
        .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1
    };
    CHECK(DEVICE(AllocateCommandBuffers)(api.device, &command, &chain.command));
    VkFenceCreateInfo fence = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    CHECK(DEVICE(CreateFence)(api.device, &fence, NULL, &chain.fence));
    return VK_SUCCESS;
}

static VkResult create_chain(VkDevice device, const VkSwapchainCreateInfoKHR *info,
                             const VkAllocationCallbacks *alloc, VkSwapchainKHR *out) {
    if (device != api.device || !info || info->surface != api.surface ||
        (info->imageFormat != VK_FORMAT_B8G8R8A8_UNORM && info->imageFormat != VK_FORMAT_B8G8R8A8_SRGB) ||
        info->imageColorSpace != VK_COLOR_SPACE_SRGB_NONLINEAR_KHR || info->imageArrayLayers != 1 ||
        info->imageSharingMode != VK_SHARING_MODE_EXCLUSIVE || info->oldSwapchain != chain.handle ||
        !info->imageExtent.width || !info->imageExtent.height || info->imageExtent.width > 8192 ||
        info->imageExtent.height > 8192 || info->imageExtent.width * info->imageExtent.height > (32u << 20))
        return error("swapchain configuration", VK_ERROR_INITIALIZATION_FAILED);
    if (!api.exit_registered && guest_cxa_atexit(retire_client, NULL, NULL))
        return error("exit cleanup", VK_ERROR_INITIALIZATION_FAILED);
    api.exit_registered = 1;
    VkSwapchainCreateInfoKHR host = *info;
    host.imageUsage |= VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
    if (chain.handle) {
        CHECK(DEVICE(DeviceWaitIdle)(device));
        release_images();
    }
    CHECK(DEVICE(CreateSwapchainKHR)(device, &host, alloc, out));
    chain.handle = *out;
    chain.size = info->imageExtent;
    VkResult rc = prepare_images();
    if (rc != VK_SUCCESS) {
        release_images();
        DEVICE(DestroySwapchainKHR)(device, *out, alloc);
        *out = VK_NULL_HANDLE;
    }
    return rc;
}

static void destroy_chain(VkDevice device, VkSwapchainKHR handle, const VkAllocationCallbacks *alloc) {
    if (!handle) return;
    if (handle == chain.handle) {
        if (DEVICE(DeviceWaitIdle)(device) != VK_SUCCESS) api.failed = 1;
        release_images();
    }
    DEVICE(DestroySwapchainKHR)(device, handle, alloc);
}

static VkResult import_frame(struct transfer *slot, void *pixels) {
    const VkExternalMemoryHandleTypeFlagBits kind = VK_EXTERNAL_MEMORY_HANDLE_TYPE_HOST_ALLOCATION_BIT_EXT;
    VkExternalMemoryBufferCreateInfo external = {
        .sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_BUFFER_CREATE_INFO, .handleTypes = kind
    };
    VkBufferCreateInfo buffer = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .pNext = &external, .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT,
        .size = (VkDeviceSize)chain.size.width * chain.size.height * 4, .sharingMode = VK_SHARING_MODE_EXCLUSIVE
    };
    VkDeviceSize capacity = (buffer.size + 16383) & ~(VkDeviceSize)16383;
    CHECK(DEVICE(CreateBuffer)(api.device, &buffer, NULL, &slot->buffer));
    VkMemoryRequirements req;
    DEVICE(GetBufferMemoryRequirements)(api.device, slot->buffer, &req);
    VkMemoryHostPointerPropertiesEXT host = {.sType = VK_STRUCTURE_TYPE_MEMORY_HOST_POINTER_PROPERTIES_EXT};
    PFN_vkGetMemoryHostPointerPropertiesEXT query = DEVICE(GetMemoryHostPointerPropertiesEXT);
    if (!query || req.size > capacity || ((uintptr_t)pixels & 16383))
        return error("Wayland buffer alignment", VK_ERROR_INVALID_EXTERNAL_HANDLE);
    CHECK(query(api.device, kind, pixels, &host));
    VkPhysicalDeviceMemoryProperties props;
    INSTANCE(GetPhysicalDeviceMemoryProperties)(api.gpu, &props);
    uint32_t index = 0;
    const VkMemoryPropertyFlags required = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
    for (; index < props.memoryTypeCount; ++index) {
        if ((req.memoryTypeBits & host.memoryTypeBits & (1u << index)) &&
            (props.memoryTypes[index].propertyFlags & required) == required) break;
    }
    if (index == props.memoryTypeCount) return error("coherent host allocation", VK_ERROR_FEATURE_NOT_PRESENT);
    VkImportMemoryHostPointerInfoEXT link = {
        .sType = VK_STRUCTURE_TYPE_IMPORT_MEMORY_HOST_POINTER_INFO_EXT, .handleType = kind, .pHostPointer = pixels
    };
    VkMemoryAllocateInfo memory = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .pNext = &link,
        .allocationSize = capacity, .memoryTypeIndex = index
    };
    CHECK(DEVICE(AllocateMemory)(api.device, &memory, NULL, &slot->memory));
    CHECK(DEVICE(BindBufferMemory)(api.device, slot->buffer, slot->memory, 0));
    slot->pixels = pixels;
    return VK_SUCCESS;
}

static VkResult present(VkQueue queue, const VkPresentInfoKHR *info) {
    if (queue != api.queue || !info || !chain.handle || info->swapchainCount != 1 ||
        info->pSwapchains[0] != chain.handle || info->pImageIndices[0] >= chain.count ||
        info->waitSemaphoreCount > 16 || api.failed)
        return error("present request", VK_ERROR_INITIALIZATION_FAILED);
    unsigned index = LX_SLOTS;
    void *pixels = lx_vulkan_frame(api.display, api.window, chain.size.width, chain.size.height, &index);
    if (!pixels || index >= LX_SLOTS) return error("Wayland frame", VK_ERROR_SURFACE_LOST_KHR);
    struct transfer *slot = &chain.slots[index];
    if (!slot->pixels) CHECK(import_frame(slot, pixels));
    if (slot->pixels != pixels) return error("Wayland buffer identity", VK_ERROR_SURFACE_LOST_KHR);
    VkCommandBuffer command = chain.command;
    VkCommandBufferBeginInfo begin = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO, .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT
    };
    CHECK(DEVICE(BeginCommandBuffer)(command, &begin));
    VkImageMemoryBarrier image = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT, .dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT,
        .oldLayout = VK_IMAGE_LAYOUT_PRESENT_SRC_KHR, .newLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
        .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED, .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .image = chain.images[info->pImageIndices[0]],
        .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}
    };
    DEVICE(CmdPipelineBarrier)(command, VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                               0, 0, NULL, 0, NULL, 1, &image);
    VkBufferImageCopy copy = {
        .imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
        .imageExtent = {chain.size.width, chain.size.height, 1}
    };
    DEVICE(CmdCopyImageToBuffer)(command, image.image, image.newLayout, slot->buffer, 1, &copy);
    image.srcAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
    image.dstAccessMask = 0;
    image.oldLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
    image.newLayout = VK_IMAGE_LAYOUT_PRESENT_SRC_KHR;
    VkMemoryBarrier memory = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER, .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_HOST_READ_BIT
    };
    DEVICE(CmdPipelineBarrier)(command, VK_PIPELINE_STAGE_TRANSFER_BIT,
                               VK_PIPELINE_STAGE_HOST_BIT | VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT,
                               0, 1, &memory, 0, NULL, 1, &image);
    CHECK(DEVICE(EndCommandBuffer)(command));
    VkPipelineStageFlags stages[16];
    for (uint32_t i = 0; i < info->waitSemaphoreCount; ++i) stages[i] = VK_PIPELINE_STAGE_TRANSFER_BIT;
    VkSubmitInfo work = {
        .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .waitSemaphoreCount = info->waitSemaphoreCount,
        .pWaitSemaphores = info->pWaitSemaphores, .pWaitDstStageMask = stages,
        .commandBufferCount = 1, .pCommandBuffers = &command
    };
    CHECK(DEVICE(QueueSubmit)(queue, 1, &work, chain.fence));
    CHECK(DEVICE(WaitForFences)(api.device, 1, &chain.fence, VK_TRUE, UINT64_C(10000000000)));
    CHECK(DEVICE(ResetFences)(api.device, 1, &chain.fence));
    VkPresentInfoKHR host = *info;
    host.waitSemaphoreCount = 0;
    host.pWaitSemaphores = NULL;
    VkResult rc = DEVICE(QueuePresentKHR)(queue, &host);
    if (rc != VK_SUCCESS && rc != VK_SUBOPTIMAL_KHR) return error("native presentation", rc);
    if (!lx_vulkan_present()) return error("Wayland submission", VK_ERROR_SURFACE_LOST_KHR);
    ++chain.frames;
    return rc;
}

#define ROUTE(symbol, target) if (!strcmp(name, "vk" #symbol)) return (PFN_vkVoidFunction)(PFN_vk##symbol)target

static PFN_vkVoidFunction route(const char *name, PFN_vkVoidFunction native);

static PFN_vkVoidFunction get_device(VkDevice device, const char *name) {
    if (!name || !device || !api.device_proc) return NULL;
    return route(name, api.device_proc(device, name));
}

static PFN_vkVoidFunction route(const char *name, PFN_vkVoidFunction native) {
    if (!native) return NULL;
    ROUTE(GetDeviceProcAddr, get_device);
    ROUTE(DestroyDevice, destroy_device);
    ROUTE(CreateSwapchainKHR, create_chain);
    ROUTE(DestroySwapchainKHR, destroy_chain);
    ROUTE(QueuePresentKHR, present);
    return native;
}

static PFN_vkVoidFunction get_instance(VkInstance instance, const char *name);

static PFN_vkVoidFunction instance_route(const char *name, int instance, int wayland) {
    ROUTE(GetInstanceProcAddr, get_instance);
    ROUTE(CreateInstance, create_instance);
    ROUTE(EnumerateInstanceExtensionProperties, extensions);
    if (instance) {
        ROUTE(DestroyInstance, destroy_instance);
        ROUTE(CreateDevice, create_device);
        if (wayland) {
            ROUTE(CreateWaylandSurfaceKHR, create_surface);
            ROUTE(GetPhysicalDeviceWaylandPresentationSupportKHR, wayland_support);
            ROUTE(DestroySurfaceKHR, destroy_surface);
            ROUTE(GetPhysicalDeviceSurfaceFormatsKHR, formats);
        }
    }
    return NULL;
}

static PFN_vkVoidFunction get_instance(VkInstance instance, const char *name) {
    if (!name || (instance && instance != api.instance)) return NULL;
    PFN_vkVoidFunction target = instance_route(name, instance != VK_NULL_HANDLE, api.wayland);
    return target ? target : route(name, api.get(instance, name));
}

void *desktop_vulkan_symbol(const char *name) {
    if (!api.library || !name || strncmp(name, "vk", 2)) return NULL;
    PFN_vkVoidFunction target = instance_route(name, 1, 1);
    return target ? target : route(name, dlsym(api.library, name));
}

int desktop_vulkan_start(void) {
#ifdef __APPLE__
    const char *path = "@executable_path/libMoltenVK.dylib";
#else
    const char *path = "libvulkan.so.1";
#endif
    void *lib = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!lib) {
        fprintf(stderr, "Vulkan loader unavailable: %s\n", dlerror());
        return 0;
    }
    api.get = dlsym(lib, "vkGetInstanceProcAddr");
    if (!api.get || !GLOBAL(CreateInstance) || !GLOBAL(EnumerateInstanceExtensionProperties)) {
        dlclose(lib);
        return 0;
    }
    api.library = lib;
    fprintf(stderr, "Linux Vulkan dispatch through %s\n", path);
    return 1;
}

int desktop_vulkan_stop(void) {
    return !api.failed && !chain.handle && (api.retired || (!api.instance && !api.surface && !api.device));
}
