#ifdef WAYLAND_EGL
#include "egl.h"
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES2/gl2.h>
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct wl_egl_window {
    intptr_t version;
    int width, height, dx, dy, attached_width, attached_height;
    void *private_data;
    void (*resize)(struct wl_egl_window *,void *);
    void (*destroy)(void *);
    void *surface;
};
union arg { uint32_t u; int32_t i; void *obj; const char *str; };
extern void *marshal(void *,uint32_t,const void *,uint32_t,uint32_t,union arg *) __asm__("_wl_proxy_marshal_array_flags");
extern int add_listener(void *,const void *,void *) __asm__("_wl_proxy_add_listener");
extern uint32_t version(void *) __asm__("_wl_proxy_get_version");
extern void *get_display(void *) __asm__("_wl_proxy_get_display");
extern int roundtrip(void *) __asm__("_wl_display_roundtrip");
extern void drop(void *) __asm__("_wl_proxy_destroy");
extern const char registry_interface[] __asm__("_wl_registry_interface");
extern const char shm_interface[] __asm__("_wl_shm_interface");
extern const char pool_interface[] __asm__("_wl_shm_pool_interface");
extern const char buffer_interface[] __asm__("_wl_buffer_interface");

static struct connection {
    void *display, *shm, *buffer;
    struct wl_egl_window *window;
    EGLDisplay native;
    EGLSurface surface;
    int width, height, fd, busy, failed;
    unsigned frames;
    void *pixels;
    unsigned char *rgba;
} w;

static EGLDisplay (*native_display)(void *);
static PFNEGLCHOOSECONFIGPROC native_config;
static PFNEGLCREATEPBUFFERSURFACEPROC native_surface;
static PFNEGLDESTROYSURFACEPROC native_destroy;
static PFNEGLQUERYSTRINGPROC native_query;
static PFNGLREADPIXELSPROC read_pixels;
static PFNGLGETERRORPROC gl_error;
static PFNGLGETSTRINGPROC gl_string;
static PFNGLFINISHPROC finish;

static void global(void *ctx, void *registry, uint32_t id, const char *name, uint32_t generation) {
    (void)ctx;
    if (!w.shm && generation && !strcmp(name,"wl_shm")) {
        union arg args[] = {{.u=id},{.str=name},{.u=1},{.obj=NULL}};
        w.shm = marshal(registry,0,shm_interface,1,0,args);
    }
}

static void remove_global(void *ctx, void *registry, uint32_t id) {
    (void)ctx;
    (void)registry;
    (void)id;
}

static void released(void *ctx, void *buffer) {
    (void)ctx;
    if (buffer != w.buffer || !w.busy) w.failed = 1;
    w.busy = 0;
}

static int setup(void) {
    static const struct {
        void (*add)(void *,void *,uint32_t,const char *,uint32_t);
        void (*remove)(void *,void *,uint32_t);
    } listener = {global,remove_global};
    union arg args[] = {{.obj = NULL}};
    void *registry = marshal(w.display,1,registry_interface,version(w.display),0,args);
    if (!registry || add_listener(registry,&listener,NULL) || roundtrip(w.display)<0) return 0;
    drop(registry);
    return w.shm != NULL;
}

static int make_buffer(void) {
    size_t size = (size_t)w.width*w.height*4;
    w.rgba = malloc(size);
    w.fd = lx_frame_pool(size,&w.pixels);
    if (!w.rgba || w.fd < 0) return 0;
    union arg pool_args[] = {{.obj=NULL},{.i=w.fd},{.u=(uint32_t)size}};
    void *pool = marshal(w.shm,0,pool_interface,version(w.shm),0,pool_args);
    if (!pool) return 0;
    union arg args[] = {{.obj=NULL},{.i=0},{.i=w.width},{.i=w.height},{.i=4*w.width},{.u=0}};
    w.buffer = marshal(pool,0,buffer_interface,version(pool),0,args);
    marshal(pool,1,NULL,version(pool),1,NULL);
    static void (*const listener[])(void *,void *) = {released};
    return w.buffer && !add_listener(w.buffer,listener,NULL) && roundtrip(w.display) >= 0;
}

static EGLDisplay display(void *pointer) {
    if (!pointer || w.display) return EGL_NO_DISPLAY;
    w.display = pointer;
    w.native = native_display(NULL);
    return w.native;
}

static const char *query(EGLDisplay dpy,EGLint key) {
    const char *raw = native_query(dpy,key);
    if (!raw || key != EGL_EXTENSIONS) return raw;
    static char filtered[2][8192];
    char *out = filtered[dpy != EGL_NO_DISPLAY];
    if (strlen(raw) >= 8192) return NULL;
    size_t length=0;
    static const char *const unsupported[] = {
        "EGL_KHR_platform_wayland","EGL_EXT_platform_wayland","EGL_EXT_buffer_age",
        "EGL_KHR_swap_buffers_with_damage","EGL_EXT_swap_buffers_with_damage","EGL_EXT_surface_compression"
    };
    while (*raw) {
        size_t n = strcspn(raw," ");
        int omit = 0;
        for (size_t i=0; i<sizeof unsupported/sizeof unsupported[0]; ++i) {
            if (n == strlen(unsupported[i]) && !memcmp(raw,unsupported[i],n)) omit = 1;
        }
        if (!omit && n) {
            if (length) out[length++] = ' ';
            memcpy(out+length,raw,n);
            length += n;
        }
        raw += n;
        while (*raw == ' ') ++raw;
    }
    out[length]=0;
    return out;
}

static EGLBoolean choose(EGLDisplay dpy, const EGLint *requested, EGLConfig *configs, EGLint count, EGLint *found) {
    EGLint settings[65];
    if (!requested || dpy != w.native) return EGL_FALSE;
    int n=0;
    while (n < 64 && requested[n] != EGL_NONE) {
        settings[n] = requested[n];
        settings[n+1] = requested[n+1];
        if (requested[n] == EGL_SURFACE_TYPE) settings[n+1] = EGL_PBUFFER_BIT;
        n += 2;
    }
    if (n == 64) return EGL_FALSE;
    settings[n] = EGL_NONE;
    return native_config(dpy,settings,configs,count,found);
}

static EGLSurface create(EGLDisplay dpy, EGLConfig config, struct wl_egl_window *window,const EGLint *attributes) {
    if (dpy != w.native || !window || window->version != 3 || w.window ||
        (attributes && attributes[0] != EGL_NONE) || window->width <= 0 || window->height <= 0 ||
        window->width > 8192 || window->height > 8192 || !window->surface ||
        get_display(window->surface) != w.display) return EGL_NO_SURFACE;
    w.window = window;
    w.width = window->width;
    w.height = window->height;
    if ((size_t)w.width*w.height*4 > (128u<<20) || !setup() || !make_buffer()) return EGL_NO_SURFACE;
    const EGLint settings[] = {EGL_WIDTH,w.width,EGL_HEIGHT,w.height,EGL_NONE};
    w.surface = native_surface(dpy,config,settings);
    return w.surface;
}

static EGLBoolean fail_frame(void) {
    if (!w.failed) fprintf(stderr,"Cannot submit Weston EGL frame %u\n",w.frames+1);
    w.failed = 1;
    lx_drop_connection();
    if (w.display) roundtrip(w.display);
    return EGL_FALSE;
}

static EGLBoolean swap(EGLDisplay dpy,EGLSurface surface) {
    if (dpy != w.native || surface != w.surface || !w.surface || w.failed || w.busy ||
        w.width != w.window->width || w.height != w.window->height) return fail_frame();
    if (!w.frames) {
        const char *renderer = (const char *)gl_string(GL_RENDERER);
        if (!renderer) return fail_frame();
#ifdef __APPLE__
        if (!strstr(renderer,"ANGLE Metal Renderer")) return fail_frame();
#endif
        fprintf(stderr,"Weston GLES renderer %s\n",renderer);
    }
#ifdef __APPLE__
    if (!w.frames) read_pixels(0,0,w.width,w.height,GL_RGBA,GL_UNSIGNED_BYTE,w.rgba);
    finish();
    if (gl_error() != GL_NO_ERROR ||
        !lx_metal_transfer(w.pixels,w.frames ? NULL : w.rgba,w.width,w.height)) return fail_frame();
#else
    read_pixels(0,0,w.width,w.height,GL_RGBA,GL_UNSIGNED_BYTE,w.rgba);
    finish();
    if (gl_error() != GL_NO_ERROR) return fail_frame();
    unsigned char *target = w.pixels;
    for (int y=0; y<w.height; ++y) {
        const unsigned char *src = w.rgba+(w.height-1-y)*w.width*4;
        for (int x=0; x<w.width; ++x) {
            target[0]=src[2];
            target[1]=src[1];
            target[2]=src[0];
            target[3]=src[3];
            target+=4;
            src+=4;
        }
    }
#endif
    void *proxy = w.window->surface;
    uint32_t v = version(proxy);
    union arg attach[] = {{.obj=w.buffer},{.i=0},{.i=0}};
    union arg damage[] = {{.i=0},{.i=0},{.i=w.width},{.i=w.height}};
    w.busy = 1;
    marshal(proxy,1,NULL,v,0,attach);
    marshal(proxy,v >= 4 ? 9 : 2,NULL,v,0,damage);
    marshal(proxy,6,NULL,v,0,NULL);
    if (roundtrip(w.display) < 0 || w.busy || w.failed) return fail_frame();
    w.window->attached_width = w.width;
    w.window->attached_height = w.height;
    ++w.frames;
    return EGL_TRUE;
}

static EGLBoolean destroy(EGLDisplay dpy,EGLSurface surface) {
    if (dpy != w.native || surface != w.surface || !w.surface) return EGL_FALSE;
    if (w.buffer) marshal(w.buffer,0,NULL,version(w.buffer),1,NULL);
    if (w.shm) drop(w.shm);
    if (lx_release_pool(w.fd)) w.failed=1;
    free(w.rgba);
    w.rgba=NULL;
    w.window=NULL;
    w.surface=EGL_NO_SURFACE;
    return native_destroy(dpy,surface);
}

extern void *imports[64] __asm__("_lx_imports");
extern const char names[] __asm__("_lx_names");
extern const uint32_t count __asm__("_lx_count");

int lx_egl_init(struct lx_library lib, void *platform, void *pbuffer) {
    if (!lx_bind(lib,display,NULL)) return 0;
    native_display = platform ? platform : dlsym(lib.egl,"eglGetDisplay");
    native_config = dlsym(lib.egl,"eglChooseConfig");
    native_surface = pbuffer ? pbuffer : dlsym(lib.egl,"eglCreatePbufferSurface");
    native_destroy = dlsym(lib.egl,"eglDestroySurface");
    native_query = dlsym(lib.egl,"eglQueryString");
    read_pixels = dlsym(lib.gles,"glReadPixels");
    gl_string = dlsym(lib.gles,"glGetString");
    gl_error = dlsym(lib.gles,"glGetError");
    finish = dlsym(lib.gles,"glFinish");
    const char *name=names;
    for (uint32_t i=0; i<count; ++i) {
        if (!strcmp(name,"eglQueryString")) imports[i] = query;
        if (!strcmp(name,"eglChooseConfig")) imports[i] = choose;
        if (!strcmp(name,"eglCreateWindowSurface")) imports[i] = create;
        if (!strcmp(name,"eglSwapBuffers")) imports[i] = swap;
        if (!strcmp(name,"eglDestroySurface")) imports[i] = destroy;
        name += strlen(name)+1;
    }
    return native_display && native_config && native_surface && native_destroy && native_query &&
           read_pixels && gl_string && gl_error && finish;
}

int lx_egl_ok(void) {
    return !w.failed && !w.surface && w.frames;
}
#endif
