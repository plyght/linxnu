#include "../wayland/egl.h"
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <dlfcn.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

extern int guest_memfd_create(const char *, unsigned) __asm__("_lx_guest_memfd_create");
extern int guest_fcntl(int, int, int) __asm__("_lx_guest_fcntl");
extern int guest_ftruncate(int, long) __asm__("_lx_guest_ftruncate");
extern void *guest_mmap(void *, size_t, int, int, int, long) __asm__("_lx_guest_mmap");
extern int guest_munmap(void *, size_t) __asm__("_lx_guest_munmap");
extern int guest_close(int) __asm__("_lx_guest_close");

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

enum { POOL_COUNT = LX_SLOTS * LX_QT_WINDOWS };
static struct mapping { int fd; size_t length; void *data; } pools[POOL_COUNT];
static int failed;

int lx_frame_pool(size_t length, void **pixels) {
    enum { LX_MFD_CLOEXEC = 1, LX_MFD_ALLOW_SEALING = 2, LX_F_ADD_SEALS = 1033,
           LX_F_SEAL_SEAL = 1, LX_F_SEAL_SHRINK = 2, LX_PROT_RW = 3, LX_MAP_SHARED = 1 };
    if (!length || length > 128u << 20 || !pixels) return -1;
    int i = 0;
    while (i < POOL_COUNT && pools[i].length) ++i;
    if (i == POOL_COUNT) return -1;
    char name[] = "qt-wayland-egl";
    int fd = guest_memfd_create(name, LX_MFD_CLOEXEC | LX_MFD_ALLOW_SEALING);
    if (fd < 0) return -1;
    if (!guest_fcntl(fd, LX_F_ADD_SEALS, LX_F_SEAL_SEAL | LX_F_SEAL_SHRINK) && !guest_ftruncate(fd, (long)length)) {
        void *area = guest_mmap(NULL, length, LX_PROT_RW, LX_MAP_SHARED, fd, 0);
        if (area != MAP_FAILED) {
            pools[i] = (struct mapping){ fd, length, area };
            *pixels = area;
            return fd;
        }
    }
    guest_close(fd);
    return -1;
}

int lx_release_pool(int fd) {
    for (int i = 0; i < POOL_COUNT; ++i) {
        if (!pools[i].length || fd != pools[i].fd) continue;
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
    fputs("Qt requested unsupported desktop GL\n", stderr);
    _exit(125);
}

void *qt_slots[50] __asm__("_lx_qt_slots");
extern const char qt_names[] __asm__("_lx_qt_names");

int desktop_qt_egl_start(void) {
#ifdef __APPLE__
    if (lx_metal_start()) return 0;
#else
    struct lx_library lib = {dlopen("libEGL.so.1", RTLD_NOW | RTLD_LOCAL),
                             dlopen("libGLESv2.so.2", RTLD_NOW | RTLD_LOCAL)};
    if (!lx_egl_open(lib, NULL, NULL)) return 0;
#endif
    const char *name = qt_names;
    size_t i = 0;
    while (*name && i < sizeof qt_slots / sizeof qt_slots[0]) {
        void *target;
        if (!strcmp(name, "eglGetPlatformDisplay")) target = platform_display;
        else if (!strcmp(name, "eglCreatePlatformWindowSurface")) target = platform_window;
        else if (!strncmp(name, "glX", 3) || !strncmp(name, "glLoad", 6) ||
                 !strcmp(name, "glOrtho") || !strcmp(name, "glMatrixMode")) target = blocked;
        else target = lx_egl_resolve(name);
        if (!target) {
            fprintf(stderr, "No EGL entry for %s\n", name);
            return 0;
        }
        qt_slots[i++] = target;
        name += strlen(name) + 1;
    }
    return !*name && i == sizeof qt_slots / sizeof qt_slots[0];
}

int desktop_qt_egl_stop(void) {
    for (int i = 0; i < POOL_COUNT; ++i) if (pools[i].length) return 0;
#ifdef __APPLE__
    return !failed && lx_metal_finish();
#else
    return !failed && lx_egl_ok();
#endif
}
