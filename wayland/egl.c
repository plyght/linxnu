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
extern int dispatch(void *) __asm__("_wl_display_dispatch");
extern int flush(void *) __asm__("_wl_display_flush");
extern const char callback_interface[] __asm__("_wl_callback_interface");
extern int roundtrip(void *) __asm__("_wl_display_roundtrip");
extern void drop(void *) __asm__("_wl_proxy_destroy");
extern const char registry_interface[] __asm__("_wl_registry_interface");
extern const char shm_interface[] __asm__("_wl_shm_interface");
extern const char pool_interface[] __asm__("_wl_shm_pool_interface");
extern const char buffer_interface[] __asm__("_wl_buffer_interface");

struct method {
    const char *name, *signature;
    const void *const *types;
};
struct interface {
    const char *name;
    int version, method_count;
    const struct method *methods;
    int event_count;
    const struct method *events;
};
static const void *const buffer_types[] = {buffer_interface,NULL};
static const struct method factory_methods[] = {
    {"destroy","",NULL},{"create_buffer","nu",buffer_types}
};
static const struct interface factory = {LX_FACTORY,1,2,factory_methods,0,NULL};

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

static struct {
    struct lx_exchange exchange;
    struct lx_target targets[LX_SLOTS];
    EGLConfig config;
    uint32_t generation;
    struct lx_image {
        EGLSurface surface;
        void *buffer, *callback;
        unsigned sequence;
        int busy;
    } images[LX_SLOTS];
    void *manager;
    unsigned current, released, done, pending, peak, limit;
#ifndef __APPLE__
    EGLContext reader;
#endif
} direct;

static PFNEGLMAKECURRENTPROC make_current;
static PFNEGLGETCURRENTCONTEXTPROC get_context;
static PFNEGLQUERYSURFACEPROC query_surface;
#ifndef __APPLE__
static PFNEGLCREATECONTEXTPROC create_context;
static PFNEGLDESTROYCONTEXTPROC destroy_context;
static PFNEGLRELEASETHREADPROC release_thread;
#endif

struct lx_exchange *lx_egl_targets(int pipelined) {
    direct.limit = pipelined ? LX_SLOTS : 1;
    direct.exchange.slots = direct.targets;
    return &direct.exchange;
}

static void image_released(void *ctx, void *buffer) {
    struct lx_image *image = ctx;
    struct lx_target *target = direct.targets+(image-direct.images);
    if (buffer != image->buffer || !image->busy || !direct.pending ||
        image->sequence != direct.released+1 || !lx_move(target,LX_RELEASED,LX_RENDER)) {
        w.failed = 1;
        return;
    }
    --direct.pending;
    ++direct.released;
    image->busy = 0;
}

static void frame_done(void *ctx, void *callback, uint32_t time) {
    (void)time;
    struct lx_image *image = ctx;
    if (callback != image->callback || image->sequence != direct.done+1) {
        w.failed = 1;
        return;
    }
    image->callback = NULL;
    ++direct.done;
    drop(callback);
}

static int native_images(EGLDisplay dpy, EGLConfig config, const EGLint *bounds) {
#ifndef __APPLE__
    const EGLint attributes[] = {EGL_CONTEXT_CLIENT_VERSION,2,EGL_NONE};
    direct.reader = create_context(dpy,config,EGL_NO_CONTEXT,attributes);
    if (!direct.reader) return 0;
    size_t bytes = (size_t)w.width*w.height*4;
    w.rgba = malloc(bytes);
    w.pixels = malloc(bytes);
    if (!w.rgba || !w.pixels) return 0;
#endif
    if (direct.generation >= UINT32_MAX/LX_SLOTS) return 0;
    direct.current = 0;
    for (unsigned i=0; i<LX_SLOTS; ++i) {
        struct lx_image *image = direct.images+i;
        struct lx_target *target = direct.targets+i;
        *image = (struct lx_image){0};
        image->surface = native_surface(dpy,config,bounds);
        if (!image->surface) return 0;
        target->width = w.width;
        target->height = w.height;
        target->token = direct.generation*LX_SLOTS+i+1;
        if (!lx_move(target,direct.generation ? LX_RETIRED : LX_EMPTY,LX_OFFERED)) return 0;
        union arg request[] = {{.obj=NULL},{.u=target->token}};
        image->buffer = marshal(direct.manager,1,buffer_interface,1,0,request);
        static void (*const listener[])(void *,void *) = {image_released};
        if (!image->buffer || add_listener(image->buffer,listener,image)) return 0;
    }
    if (roundtrip(w.display) < 0) return 0;
    for (unsigned i=0; i<LX_SLOTS; ++i)
        if (atomic_load(&direct.targets[i].stage) != LX_RENDER) return 0;
    ++direct.generation;
    return 1;
}

static int present_image(void) {
    struct lx_image *image = direct.images+direct.current;
    struct lx_target *target = direct.targets+direct.current;
    if (image->busy || image->callback || direct.pending >= direct.limit) return 0;
    EGLContext context = get_context();
#ifdef __APPLE__
    int sync = lx_metal_fence(w.native,direct.current+1);
    if (sync < 0) return 0;
    if (!sync) finish();
    if (!w.frames) fprintf(stderr,"Wayland producer sync %s\n",sync ? "Metal shared event" : "glFinish");
#else
    finish();
#endif
    if (!context || gl_error() != GL_NO_ERROR ||
        !make_current(w.native,EGL_NO_SURFACE,EGL_NO_SURFACE,EGL_NO_CONTEXT) ||
        !lx_move(target,LX_RENDER,LX_SUBMITTED)) return 0;
    void *proxy = w.window->surface;
    uint32_t v = version(proxy);
    union arg args[] = {{.obj=NULL}};
    image->callback = marshal(proxy,3,callback_interface,1,0,args);
    static void (*const listener[])(void *,void *,uint32_t) = {frame_done};
    if (!image->callback || add_listener(image->callback,listener,image)) return 0;
    union arg attach[] = {{.obj=image->buffer},{.i=0},{.i=0}};
    union arg damage[] = {{.i=0},{.i=0},{.i=w.width},{.i=w.height}};
    image->busy = 1;
    image->sequence = ++w.frames;
    if (++direct.pending > direct.peak) direct.peak = direct.pending;
    marshal(proxy,1,NULL,v,0,attach);
    marshal(proxy,v >= 4 ? 9 : 2,NULL,v,0,damage);
    marshal(proxy,6,NULL,v,0,NULL);
    if (flush(w.display) < 0) return 0;
    direct.current = (direct.current+1)%LX_SLOTS;
    struct lx_image *next = direct.images+direct.current;
    while (!w.failed && (next->busy || next->callback ||
                          (direct.limit == 1 && (image->busy || image->callback)))) {
        if (dispatch(w.display) < 0) return 0;
    }
    if (w.failed || atomic_load(&direct.targets[direct.current].stage) != LX_RENDER ||
        !make_current(w.native,next->surface,next->surface,context)) return 0;
    w.window->attached_width = w.width;
    w.window->attached_height = w.height;
    return 1;
}

static EGLBoolean destroy_images(int final) {
    if (roundtrip(w.display) < 0 || w.failed || direct.pending || direct.done != w.frames ||
        direct.released != w.frames) return EGL_FALSE;
    for (unsigned i=0; i<LX_SLOTS; ++i) {
        struct lx_image *image = direct.images+i;
        if (image->busy || image->callback || atomic_load(&direct.targets[i].stage) != LX_RENDER)
            return EGL_FALSE;
        marshal(image->buffer,0,NULL,1,1,NULL);
    }
    if (final) marshal(direct.manager,0,NULL,1,1,NULL);
    if (roundtrip(w.display) < 0) return EGL_FALSE;
    for (unsigned i=0; i<LX_SLOTS; ++i) {
        if (atomic_load(&direct.targets[i].stage) != LX_RETIRED ||
            !native_destroy(w.native,direct.images[i].surface)) return EGL_FALSE;
    }
#ifndef __APPLE__
    if (!destroy_context(w.native,direct.reader)) return EGL_FALSE;
    free(w.rgba);
    free(w.pixels);
    w.rgba = NULL;
    w.pixels = NULL;
#else
    if (!final) lx_metal_retire();
#endif
    if (!final) return EGL_TRUE;
    w.window->private_data = NULL;
    w.window->resize = NULL;
    w.window = NULL;
    w.surface = EGL_NO_SURFACE;
    if (direct.generation > 1) fprintf(stderr,"Wayland rendered at %u negotiated sizes\n",direct.generation);
    fprintf(stderr,"Wayland GPU buffers %u submitted, %u released, %u callbacks, %u peak in flight\n",
            w.frames,direct.released,direct.done,direct.peak);
    return EGL_TRUE;
}

#ifndef __APPLE__
static void convert(void) {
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
}

const uint32_t *lx_egl_capture(uint32_t slot) {
    if (!slot || slot > LX_SLOTS || atomic_load(&direct.targets[slot-1].stage) != LX_READING) return NULL;
    EGLSurface surface = direct.images[slot-1].surface;
    if (!make_current(w.native,surface,surface,direct.reader)) return NULL;
    read_pixels(0,0,w.width,w.height,GL_RGBA,GL_UNSIGNED_BYTE,w.rgba);
    finish();
    if (gl_error() != GL_NO_ERROR ||
        !make_current(w.native,EGL_NO_SURFACE,EGL_NO_SURFACE,EGL_NO_CONTEXT) || !release_thread()) return NULL;
    convert();
    return w.pixels;
}
#endif

static void global(void *ctx, void *registry, uint32_t id, const char *name, uint32_t generation) {
    (void)ctx;
    if (direct.limit && !direct.manager && generation && !strcmp(name,LX_FACTORY)) {
        union arg args[] = {{.u=id},{.str=name},{.u=1},{.obj=NULL}};
        direct.manager = marshal(registry,0,&factory,1,0,args);
    } else if (!direct.limit && !w.shm && generation && !strcmp(name,"wl_shm")) {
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
    return direct.limit ? direct.manager != NULL : w.shm != NULL;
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

static EGLSurface resolve(EGLSurface surface) {
    if (direct.limit && surface && surface == w.surface) return direct.images[direct.current].surface;
    return surface;
}

static EGLBoolean bind_surface(EGLDisplay display, EGLSurface draw, EGLSurface read, EGLContext context) {
    return make_current(display,resolve(draw),resolve(read),context);
}

static EGLBoolean inspect(EGLDisplay display, EGLSurface surface, EGLint field, EGLint *value) {
    return query_surface(display,resolve(surface),field,value);
}

static int replace_images(struct wl_egl_window *window) {
    if (window != w.window || window->dx || window->dy || window->width <= 0 || window->height <= 0 ||
        window->width > 8192 || window->height > 8192 ||
        (size_t)window->width*window->height*4 > (128u<<20)) return 0;
    if (window->width == w.width && window->height == w.height) return 1;
    EGLContext context = get_context();
    if (context && !make_current(w.native,EGL_NO_SURFACE,EGL_NO_SURFACE,EGL_NO_CONTEXT)) return 0;
    if (!destroy_images(0)) return 0;
    w.width = window->width;
    w.height = window->height;
    const EGLint settings[] = {EGL_WIDTH,w.width,EGL_HEIGHT,w.height,EGL_NONE};
    if (!native_images(w.native,direct.config,settings)) return 0;
    return !context || bind_surface(w.native,w.surface,w.surface,context);
}

static void resize(struct wl_egl_window *window, void *private_data) {
    if (private_data != &direct || w.failed || !replace_images(window)) {
        w.failed = 1;
        lx_drop_connection();
    }
}

static EGLSurface create(EGLDisplay dpy, EGLConfig config, struct wl_egl_window *window,const EGLint *attributes) {
    if (dpy != w.native || !window || window->version != 3 || w.window ||
        (attributes && attributes[0] != EGL_NONE) || window->width <= 0 || window->height <= 0 ||
        window->width > 8192 || window->height > 8192 || !window->surface ||
        get_display(window->surface) != w.display) return EGL_NO_SURFACE;
    w.window = window;
    w.width = window->width;
    w.height = window->height;
    if ((size_t)w.width*w.height*4 > (128u<<20) || !setup()) return EGL_NO_SURFACE;
    const EGLint settings[] = {EGL_WIDTH,w.width,EGL_HEIGHT,w.height,EGL_NONE};
    if (direct.limit) {
        if (window->private_data || window->resize || !native_images(dpy,config,settings)) return EGL_NO_SURFACE;
        direct.config = config;
        w.surface = (EGLSurface)&direct;
        window->private_data = &direct;
        window->resize = resize;
    } else {
        if (!make_buffer()) return EGL_NO_SURFACE;
        w.surface = native_surface(dpy,config,settings);
    }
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
    if (direct.limit) return present_image() ? EGL_TRUE : fail_frame();
#ifdef __APPLE__
    if (!w.frames) read_pixels(0,0,w.width,w.height,GL_RGBA,GL_UNSIGNED_BYTE,w.rgba);
    finish();
    if (gl_error() != GL_NO_ERROR ||
        !lx_metal_transfer(w.pixels,w.frames ? NULL : w.rgba,w.width,w.height)) return fail_frame();
#else
    read_pixels(0,0,w.width,w.height,GL_RGBA,GL_UNSIGNED_BYTE,w.rgba);
    finish();
    if (gl_error() != GL_NO_ERROR) return fail_frame();
    convert();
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
    if (direct.limit) return destroy_images(1);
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
    make_current = dlsym(lib.egl,"eglMakeCurrent");
    get_context = dlsym(lib.egl,"eglGetCurrentContext");
    query_surface = dlsym(lib.egl,"eglQuerySurface");
    if (!make_current || !get_context || !query_surface) return 0;
#ifndef __APPLE__
    create_context = dlsym(lib.egl,"eglCreateContext");
    destroy_context = dlsym(lib.egl,"eglDestroyContext");
    release_thread = dlsym(lib.egl,"eglReleaseThread");
    if (!create_context || !destroy_context || !release_thread) return 0;
#endif
    const char *name=names;
    for (uint32_t i=0; i<count; ++i) {
        if (!strcmp(name,"eglQueryString")) imports[i] = query;
        if (!strcmp(name,"eglChooseConfig")) imports[i] = choose;
        if (!strcmp(name,"eglCreateWindowSurface")) imports[i] = create;
        if (!strcmp(name,"eglMakeCurrent")) imports[i] = bind_surface;
        if (!strcmp(name,"eglQuerySurface")) imports[i] = inspect;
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
