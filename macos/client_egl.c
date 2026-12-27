#include "../wayland/egl.h"
#include "events.h"
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

extern int guest_memfd_create(const char *, unsigned) __asm__("_lx_guest_memfd_create");
extern int guest_fcntl(int, int, int) __asm__("_lx_guest_fcntl");
extern int guest_ftruncate(int, long) __asm__("_lx_guest_ftruncate");
extern void *guest_mmap(void *, size_t, int, int, int, long) __asm__("_lx_guest_mmap");
extern int guest_munmap(void *, size_t) __asm__("_lx_guest_munmap");
extern int guest_close(int) __asm__("_lx_guest_close");

#ifdef LINXNU_QT
struct format { void *data; };
extern void format_init(struct format *) __asm__("_lx_qt_init_format");
extern void format_drop(struct format *) __asm__("_lx_qt_drop_format");
extern void format_type(struct format *, int) __asm__("_lx_qt_type");
extern void format_version(struct format *, int, int) __asm__("_lx_qt_version");
extern void format_default(const struct format *) __asm__("_lx_qt_set_format");

void qt_prepare(void) __asm__("_lx_qt_prepare");
void qt_prepare(void) {
    enum { QT_OPENGL_ES = 2 };
    struct format f;
    format_init(&f);
    format_type(&f, QT_OPENGL_ES);
    format_version(&f, 3, 0);
    format_default(&f);
    format_drop(&f);
    fputs("Qt Wayland requested OpenGL ES 3.0\n", stderr);
}
#endif

enum { POOL_COUNT = LX_SLOTS * LX_CLIENT_WINDOWS };
static struct mapping { int fd; size_t length; void *data; } pools[POOL_COUNT];
static int failed;
static int transfer;
#ifdef LINXNU_VULKAN
extern int session_graphics;
#endif

int lx_client_transfer(void) {
    return transfer;
}

int lx_frame_pool(size_t length, void **pixels) {
    enum { LX_MFD_CLOEXEC = 1, LX_MFD_ALLOW_SEALING = 2, LX_F_ADD_SEALS = 1033,
           LX_F_SEAL_SEAL = 1, LX_F_SEAL_SHRINK = 2, LX_PROT_RW = 3, LX_MAP_SHARED = 1 };
    if (!length || length > 128u << 20 || !pixels) return -1;
#ifdef LINXNU_VULKAN
    if (session_graphics == 2) length = (length + 16383) & ~(size_t)16383;
#endif
    int i = 0;
    while (i < POOL_COUNT && pools[i].length) ++i;
    if (i == POOL_COUNT) return -1;
    char name[] = "client-wayland-egl";
    int fd = guest_memfd_create(name, LX_MFD_CLOEXEC | LX_MFD_ALLOW_SEALING);
    if (fd < 0) return -1;
    int alias = -1;
    int frame = transfer;
#if defined(__APPLE__) && defined(LINXNU_VULKAN)
    if (session_graphics == 2) {
        const char *upload = getenv("LINXNU_METAL_UPLOAD");
        frame = upload && (!strcmp(upload, "required") || !strcmp(upload, "verify"));
    }
#endif
    size_t span = 0;
    if (guest_fcntl(fd, LX_F_ADD_SEALS, LX_F_SEAL_SEAL | LX_F_SEAL_SHRINK)) goto fail;
    if (frame) {
        alias = desktop_client_frame(fd, length, guest_ftruncate, &span);
        if (alias < 0) goto fail;
    } else if (guest_ftruncate(fd, (long)length)) goto fail;
    void *area = guest_mmap(NULL, length, LX_PROT_RW, LX_MAP_SHARED, fd, 0);
    if (area == MAP_FAILED) goto fail;
#ifdef __APPLE__
    if (alias >= 0 && transfer) lx_metal_register(area, alias, span);
#endif
    if (alias >= 0) close(alias);
    pools[i] = (struct mapping){ fd, length, area };
    *pixels = area;
    return fd;
fail:
    if (alias >= 0) close(alias);
    guest_close(fd);
    return -1;
}

int lx_release_pool(int fd) {
    for (int i = 0; i < POOL_COUNT; ++i) {
        if (!pools[i].length || fd != pools[i].fd) continue;
#ifdef __APPLE__
        if (transfer) lx_metal_unregister(pools[i].data);
#endif
        int result = guest_munmap(pools[i].data, pools[i].length);
        if (guest_close(fd) || result) return -1;
        pools[i] = (struct mapping){0};
        return 0;
    }
    return -1;
}

void lx_drop_connection(void) {
    failed = 1;
}

static EGLDisplay platform_display(EGLenum mode, void *display, const EGLAttrib *attrs) {
    PFNEGLGETPLATFORMDISPLAYEXTPROC method = lx_egl_resolve("eglGetPlatformDisplayEXT");
    if (!method || (attrs && attrs[0] != EGL_NONE)) return EGL_NO_DISPLAY;
    return method(mode, display, NULL);
}

static EGLSurface platform_window(EGLDisplay dpy, EGLConfig config, void *window, const EGLAttrib *attrs) {
    PFNEGLCREATEPLATFORMWINDOWSURFACEEXTPROC method = lx_egl_resolve("eglCreatePlatformWindowSurfaceEXT");
    if (!method || (attrs && attrs[0] != EGL_NONE)) return EGL_NO_SURFACE;
    return method(dpy, config, window, NULL);
}

static void blocked(void) {
    fputs(LX_EGL_SOURCE " requested unsupported desktop GL\n", stderr);
    _exit(125);
}

extern void *egl_slots[256] __asm__("_lx_egl_slots");
extern const uint64_t egl_count __asm__("_lx_egl_count");
extern const char egl_names[] __asm__("_lx_egl_names");

int desktop_egl_start(void) {
    if (!egl_count || egl_count > sizeof egl_slots / sizeof egl_slots[0]) return 0;
#ifdef LINXNU_VULKAN
    if (session_graphics == 2) {
        if (!desktop_vulkan_start()) return 0;
        const char *slot = egl_names;
        int entry = 0;
        size_t i = 0;
        while (*slot && i < egl_count) {
            void *target = blocked;
            if (!strncmp(slot, "vk", 2)) {
                target = desktop_vulkan_symbol(slot);
                if (!target) {
                    fprintf(stderr, "No Vulkan entry for %s\n", slot);
                    return 0;
                }
                if (!strcmp(slot, "vkGetInstanceProcAddr")) entry = 1;
            }
            egl_slots[i++] = target;
            slot += strlen(slot) + 1;
        }
        return entry && !*slot && i == egl_count;
    }
#endif
    const char *mode = getenv(LX_EGL_TRANSFER);
    const char *upload = getenv("LINXNU_METAL_UPLOAD");
#ifdef __APPLE__
    if (lx_metal_start()) return 0;
#else
    struct lx_library lib = {dlopen("libEGL.so.1", RTLD_NOW | RTLD_LOCAL),
                             dlopen("libGLESv2.so.2", RTLD_NOW | RTLD_LOCAL)};
    if (!lx_egl_open(lib, NULL, NULL)) return 0;
#endif
    transfer = lx_metal_required() || (mode && !strcmp(mode, "verify") && upload && !strcmp(upload, "verify"));
    if (mode && !transfer) return 0;
    const char *name = egl_names;
    size_t i = 0;
    while (*name && i < egl_count) {
        void *target;
        if (!strncmp(name, "vk", 2) || !strcmp(name, "gtkUnavailable")) target = blocked;
        else if (!strncmp(name, "gtk_optional_", 13)) {
            target = lx_egl_resolve(name + 13);
            if (!target) target = blocked;
        }
        else if (!strcmp(name, "eglGetPlatformDisplay")) target = platform_display;
        else if (!strcmp(name, "eglCreatePlatformWindowSurface")) target = platform_window;
        else if (!strncmp(name, "glX", 3) || !strncmp(name, "glLoad", 6) ||
                 !strcmp(name, "glOrtho") || !strcmp(name, "glMatrixMode")) target = blocked;
        else target = lx_egl_resolve(name);
        if (!target) {
            fprintf(stderr, "No EGL entry for %s\n", name);
            return 0;
        }
        egl_slots[i++] = target;
        name += strlen(name) + 1;
    }
    return !*name && i == egl_count;
}

int desktop_egl_stop(void) {
#ifdef LINXNU_VULKAN
    if (session_graphics == 2) {
        if (!desktop_vulkan_stop()) return 0;
        for (int i = 0; i < POOL_COUNT; ++i) if (pools[i].length) return 0;
        return !failed;
    }
#endif
    for (int i = 0; i < POOL_COUNT; ++i) if (pools[i].length) return 0;
#ifdef __APPLE__
    return !failed && lx_metal_finish();
#else
    return !failed && lx_egl_ok();
#endif
}
