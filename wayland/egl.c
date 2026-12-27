#ifdef WAYLAND_EGL
#include "egl.h"
#include <EGL/egl.h>
#include <EGL/eglext.h>
#ifdef __APPLE__
#include <GLES2/gl2.h>
#else
#include <GLES3/gl3.h>
#endif
#include <GLES2/gl2ext.h>
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#ifdef LINXNU_WINIT
#include "../macos/events.h"
#include <sys/mman.h>
#endif

#if defined(LINXNU_WESTON_CLIENT) || defined(LINXNU_CLIENT_EGL)
enum { SHM_SLOTS = LX_SLOTS };
#else
enum { SHM_SLOTS = 1 };
#endif

struct wl_egl_window {
    intptr_t version;
    int width, height, dx, dy, attached_width, attached_height;
    void *private_data;
    void (*resize)(struct wl_egl_window *,void *);
    void (*destroy)(void *);
    void *surface;
};
union arg { uint32_t u; int32_t i; void *obj; const char *str; };
#ifdef PACKAGED_WAYLAND
#define WL(name) __asm__(#name)
#else
#define WL(name) __asm__("_" #name)
#endif
extern void *marshal(void *,uint32_t,const void *,uint32_t,uint32_t,union arg *) WL(wl_proxy_marshal_array_flags);
extern int add_listener(void *,const void *,void *) WL(wl_proxy_add_listener);
extern uint32_t version(void *) WL(wl_proxy_get_version);
extern void *get_display(void *) WL(wl_proxy_get_display);
extern void *create_queue(void *) WL(wl_display_create_queue);
extern void destroy_queue(void *) WL(wl_event_queue_destroy);
extern void *wrap(void *) WL(wl_proxy_create_wrapper);
extern void unwrap(void *) WL(wl_proxy_wrapper_destroy);
extern void set_queue(void *,void *) WL(wl_proxy_set_queue);
extern int dispatch(void *,void *) WL(wl_display_dispatch_queue);
#ifdef LINXNU_VULKAN
#ifdef PACKAGED_WAYLAND
extern int dispatch_timeout(void *,void *,const struct timespec *) WL(wl_display_dispatch_queue_timeout);
#else
extern int dispatch_timeout(void *,void *,const struct timespec *) WL(lx_wl_dispatch_timeout);
#endif
#endif
extern int flush(void *) WL(wl_display_flush);
extern const char callback_interface[] WL(wl_callback_interface);
extern int roundtrip(void *,void *) WL(wl_display_roundtrip_queue);
extern void drop(void *) WL(wl_proxy_destroy);
extern const char registry_interface[] WL(wl_registry_interface);
extern const char shm_interface[] WL(wl_shm_interface);
extern const char pool_interface[] WL(wl_shm_pool_interface);
extern const char buffer_interface[] WL(wl_buffer_interface);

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

struct connection {
    void *display, *queue, *proxy, *shm;
    struct wl_egl_window *window;
    EGLDisplay native;
    EGLSurface surface, shared;
    int width, height, failed;
    unsigned frames, platform_display, platform_window, fallback;
    unsigned long long submitted_bytes;
    void *pixels;
    unsigned char *rgba;
};

static struct lx_library native;
static PFNEGLGETPROCADDRESSPROC native_proc;
static PFNEGLGETCONFIGATTRIBPROC config_attribute;
static PFNEGLGETCURRENTSURFACEPROC current_surface;
static PFNEGLGETERRORPROC native_error;
static _Thread_local EGLint platform_error;
static EGLDisplay (*native_display)(void *);
static PFNEGLCHOOSECONFIGPROC native_config;
static PFNEGLCREATEPBUFFERSURFACEPROC native_surface;
static PFNEGLDESTROYSURFACEPROC native_destroy;
static PFNEGLQUERYSTRINGPROC native_query;
static PFNGLREADPIXELSPROC read_pixels;
static PFNGLGETERRORPROC gl_error;
static PFNGLGETSTRINGPROC gl_string;
static PFNGLFINISHPROC finish;

struct presentation {
    struct lx_exchange exchange;
    struct lx_target targets[LX_SLOTS];
    EGLConfig config;
    uint32_t generation;
    struct lx_image {
        EGLSurface surface;
        void *buffer, *callback, *pixels;
        int fd, width, height;
        unsigned sequence;
        int busy;
    } images[LX_CLIENT_SLOTS];
    void *manager;
    unsigned current, released, done, pending, peak, limit;
#ifndef __APPLE__
    EGLContext reader;
#endif
};

#ifdef LINXNU_CLIENT_EGL
static struct window_state {
    struct connection link;
    struct presentation frames;
} windows[LX_CLIENT_WINDOWS];
static _Thread_local unsigned active_window;
static unsigned completed;
#define w (windows[active_window].link)
#define direct (windows[active_window].frames)

static int activate(unsigned i) {
    if (i >= LX_CLIENT_WINDOWS) return 0;
    active_window = i;
#ifdef __APPLE__
    lx_metal_select(i);
#endif
    return 1;
}

static int select_surface(EGLSurface surface) {
    for (unsigned i=0; i<LX_CLIENT_WINDOWS; ++i)
        if (surface && surface == windows[i].link.surface) return activate(i);
    return 0;
}

static int select_window(struct wl_egl_window *window) {
    unsigned slot = LX_CLIENT_WINDOWS;
    for (unsigned i=0; i<LX_CLIENT_WINDOWS; ++i) {
        if (windows[i].link.window == window || windows[i].link.failed) return 0;
        if (!windows[i].link.window && slot == LX_CLIENT_WINDOWS) slot = i;
    }
    if (slot == LX_CLIENT_WINDOWS) return 0;
    struct connection link = {.display=w.display,.native=w.native,.platform_display=w.platform_display};
    windows[slot] = (struct window_state){.link=link};
    return activate(slot);
}
#else
static struct connection w;
static struct presentation direct;
#endif

static PFNEGLMAKECURRENTPROC make_current;
static PFNEGLGETCURRENTCONTEXTPROC get_context;
static PFNEGLQUERYSURFACEPROC query_surface;
#if !defined(__APPLE__) || defined(LINXNU_WINIT)
static PFNGLGETINTEGERVPROC get_integer;
#endif
#ifndef __APPLE__
static PFNEGLCREATECONTEXTPROC create_context;
static PFNEGLDESTROYCONTEXTPROC destroy_context;
static PFNEGLRELEASETHREADPROC release_thread;
static PFNGLPIXELSTOREIPROC pixel_store;
static PFNGLBINDBUFFERPROC bind_buffer;
static int gl_extension(const char *);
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
        (direct.limit && (image->sequence != direct.released+1 || !lx_move(target,LX_RELEASED,LX_RENDER)))) {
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
    w.pixels = malloc((size_t)w.width*w.height*4);
    if (!w.pixels) return 0;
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
    if (roundtrip(w.display,w.queue) < 0) return 0;
    for (unsigned i=0; i<LX_SLOTS; ++i)
        if (atomic_load(&direct.targets[i].stage) != LX_RENDER) return 0;
    ++direct.generation;
    return 1;
}

static int queue_image(struct lx_image *image, int pace) {
    void *proxy = w.proxy;
    uint32_t v = version(proxy);
    if (pace) {
        union arg args[] = {{.obj=NULL}};
        image->callback = marshal(proxy,3,callback_interface,1,0,args);
        static void (*const listener[])(void *,void *,uint32_t) = {frame_done};
        if (!image->callback || add_listener(image->callback,listener,image)) {
            fprintf(stderr,"Unable to register Wayland frame callback\n");
            return 0;
        }
    }
    union arg attach[] = {{.obj=image->buffer},{.i=0},{.i=0}};
    union arg damage[] = {{.i=0},{.i=0},{.i=w.width},{.i=w.height}};
    image->busy = 1;
    image->sequence = ++w.frames;
    if (++direct.pending > direct.peak) direct.peak = direct.pending;
    marshal(proxy,1,NULL,v,0,attach);
    marshal(proxy,v >= 4 ? 9 : 2,NULL,v,0,damage);
    marshal(proxy,6,NULL,v,0,NULL);
    return flush(w.display) >= 0;
}

static int present_image(void) {
    struct lx_image *image = direct.images+direct.current;
    struct lx_target *target = direct.targets+direct.current;
    if (image->busy || image->callback || direct.pending >= direct.limit) return 0;
    EGLContext context = get_context();
    if (!context) {
        fprintf(stderr,"No current EGL context at frame submission\n");
        return 0;
    }
    GLenum error = gl_error();
    if (error != GL_NO_ERROR) {
        fprintf(stderr,"GLES error %#x before producer synchronization\n",error);
        return 0;
    }
#ifdef __APPLE__
    int sync = lx_metal_fence(w.native,direct.current+1);
    if (sync < 0) return 0;
    if (!sync) finish();
    if (!w.frames) fprintf(stderr,"Wayland producer sync %s\n",sync ? "Metal shared event" : "glFinish");
#else
    finish();
#endif
    error = gl_error();
    if (error != GL_NO_ERROR) {
        fprintf(stderr,"GLES error %#x during producer synchronization\n",error);
        return 0;
    }
    if (!make_current(w.native,EGL_NO_SURFACE,EGL_NO_SURFACE,EGL_NO_CONTEXT)) {
        fprintf(stderr,"EGL context release failed with %#x\n",native_error());
        return 0;
    }
    if (!lx_move(target,LX_RENDER,LX_SUBMITTED)) {
        fprintf(stderr,"Unexpected render target stage %d\n",atomic_load(&target->stage));
        return 0;
    }
    if (!queue_image(image,1)) return 0;
    direct.current = (direct.current+1)%LX_SLOTS;
    struct lx_image *next = direct.images+direct.current;
    while (!w.failed && (next->busy || next->callback ||
                          (direct.limit == 1 && (image->busy || image->callback)))) {
        if (dispatch(w.display,w.queue) < 0) return 0;
    }
    if (w.failed || atomic_load(&direct.targets[direct.current].stage) != LX_RENDER ||
        !make_current(w.native,next->surface,next->surface,context)) return 0;
    w.window->attached_width = w.width;
    w.window->attached_height = w.height;
    return 1;
}

static void clear_queue(void) {
    if (w.proxy) unwrap(w.proxy);
    if (w.queue) destroy_queue(w.queue);
    w.proxy = NULL;
    w.queue = NULL;
}

static EGLBoolean destroy_images(int final) {
    if (roundtrip(w.display,w.queue) < 0 || w.failed || direct.pending || direct.done != w.frames ||
        direct.released != w.frames) return EGL_FALSE;
    for (unsigned i=0; i<LX_SLOTS; ++i) {
        struct lx_image *image = direct.images+i;
        if (image->busy || image->callback || atomic_load(&direct.targets[i].stage) != LX_RENDER)
            return EGL_FALSE;
        marshal(image->buffer,0,NULL,1,1,NULL);
    }
    if (final) marshal(direct.manager,0,NULL,1,1,NULL);
    if (roundtrip(w.display,w.queue) < 0) return EGL_FALSE;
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
    clear_queue();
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
static void convert(unsigned char *target) {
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

static int read_frame(unsigned char *target) {
    const char *version = (const char *)gl_string(GL_VERSION);
    if (!version) return 0;
    int modern = !strncmp(version,"OpenGL ES 3.",12);
    int subimage = modern || gl_extension("GL_NV_pack_subimage");
    int reverse = gl_extension("GL_ANGLE_pack_reverse_row_order");
    GLint pbo = 0, format = 0, type = 0;
    if (modern || gl_extension("GL_NV_pixel_buffer_object")) get_integer(GL_PIXEL_PACK_BUFFER_BINDING,&pbo);
    if (reverse && gl_extension("GL_EXT_read_format_bgra")) {
        get_integer(GL_IMPLEMENTATION_COLOR_READ_FORMAT,&format);
        get_integer(GL_IMPLEMENTATION_COLOR_READ_TYPE,&type);
    }
    int bgra = format == GL_BGRA_EXT && type == GL_UNSIGNED_BYTE;
    struct { GLenum name; GLint value, saved; } pack[] = {
        {GL_PACK_ALIGNMENT,4,0},
        {subimage ? GL_PACK_ROW_LENGTH : 0,0,0},
        {subimage ? GL_PACK_SKIP_ROWS : 0,0,0},
        {subimage ? GL_PACK_SKIP_PIXELS : 0,0,0},
        {reverse ? GL_PACK_REVERSE_ROW_ORDER_ANGLE : 0,bgra,0}
    };
    size_t count = sizeof pack/sizeof *pack;
    for (size_t i=0; i<count; ++i)
        if (pack[i].name) get_integer(pack[i].name,&pack[i].saved);
    if (gl_error() != GL_NO_ERROR) return 0;
    if (!bgra && !w.rgba && !(w.rgba = malloc((size_t)w.width*w.height*4))) return 0;
    if (pbo) bind_buffer(GL_PIXEL_PACK_BUFFER,0);
    for (size_t i=0; i<count; ++i)
        if (pack[i].saved != pack[i].value) pixel_store(pack[i].name,pack[i].value);
    int ok = gl_error() == GL_NO_ERROR;
    if (ok) {
        read_pixels(0,0,w.width,w.height,bgra ? GL_BGRA_EXT : GL_RGBA,GL_UNSIGNED_BYTE,bgra ? target : w.rgba);
        finish();
    }
    for (size_t i=0; i<count; ++i)
        if (pack[i].saved != pack[i].value) pixel_store(pack[i].name,pack[i].saved);
    if (pbo) bind_buffer(GL_PIXEL_PACK_BUFFER,(GLuint)pbo);
    if (gl_error() != GL_NO_ERROR || !ok) return 0;
    if (!bgra) convert(target);
    return 1;
}

const uint32_t *lx_egl_capture(uint32_t slot) {
    if (!slot || slot > LX_SLOTS || atomic_load(&direct.targets[slot-1].stage) != LX_READING) return NULL;
    EGLSurface surface = direct.images[slot-1].surface;
    if (!make_current(w.native,surface,surface,direct.reader)) return NULL;
    int ok = read_frame(w.pixels);
    if (!make_current(w.native,EGL_NO_SURFACE,EGL_NO_SURFACE,EGL_NO_CONTEXT) || !release_thread() || !ok) return NULL;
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

static int setup(int (*sync_queue)(void *,void *)) {
    static const struct {
        void (*add)(void *,void *,uint32_t,const char *,uint32_t);
        void (*remove)(void *,void *,uint32_t);
    } listener = {global,remove_global};
    union arg args[] = {{.obj = NULL}};
    w.queue = create_queue(w.display);
    w.proxy = wrap(w.window->surface);
    if (!w.queue || !w.proxy) return 0;
    void *wrapper = wrap(w.display);
    if (!wrapper) return 0;
    set_queue(w.proxy,w.queue);
    set_queue(wrapper,w.queue);
    void *registry = marshal(wrapper,1,registry_interface,version(w.display),0,args);
    unwrap(wrapper);
    if (!registry) return 0;
    int ok = !add_listener(registry,&listener,NULL) && sync_queue(w.display,w.queue) >= 0;
    drop(registry);
    return ok && (direct.limit ? direct.manager != NULL : w.shm != NULL);
}

static int discard_buffer(struct lx_image *image) {
    if (!image->buffer) return 1;
    marshal(image->buffer,0,NULL,version(image->buffer),1,NULL);
    image->buffer = NULL;
    image->pixels = NULL;
    return !lx_release_pool(image->fd);
}

static int release_buffer(struct lx_image *image) {
    return !image->busy && !image->callback && discard_buffer(image);
}

static int make_buffer(struct lx_image *image) {
    if (image->buffer && image->width == w.width && image->height == w.height) return 1;
    if (!release_buffer(image)) return 0;
    size_t size = (size_t)w.width*w.height*4;
    image->fd = lx_frame_pool(size,&image->pixels);
    if (image->fd < 0) return 0;
    union arg pool_args[] = {{.obj=NULL},{.i=image->fd},{.u=(uint32_t)size}};
    void *pool = marshal(w.shm,0,pool_interface,version(w.shm),0,pool_args);
    if (pool) {
        union arg args[] = {{.obj=NULL},{.i=0},{.i=w.width},{.i=w.height},{.i=4*w.width},{.u=0}};
        image->buffer = marshal(pool,0,buffer_interface,version(pool),0,args);
        marshal(pool,1,NULL,version(pool),1,NULL);
    }
    if (!image->buffer) {
        lx_release_pool(image->fd);
        image->pixels = NULL;
        return 0;
    }
    image->width = w.width;
    image->height = w.height;
    static void (*const listener[])(void *,void *) = {image_released};
    if (!add_listener(image->buffer,listener,image)) return 1;
    discard_buffer(image);
    return 0;
}

static void unmap_window(void) {
    union arg blank[] = {{.obj=NULL},{.i=0},{.i=0}};
    marshal(w.proxy,1,NULL,version(w.proxy),0,blank);
    marshal(w.proxy,6,NULL,version(w.proxy),0,NULL);
}

#ifdef LINXNU_VULKAN
static struct wl_egl_window vulkan_window;
static unsigned vulkan_index = LX_CLIENT_WINDOWS;
static unsigned vulkan_first_frame;
static int vulkan_acquired;

static int vulkan_wait(const int *synced, const struct lx_image *image) {
    struct timespec end;
    if (clock_gettime(CLOCK_MONOTONIC,&end)) return 0;
    end.tv_sec += !synced && direct.done < vulkan_first_frame ? 30 : 10;
    while (synced ? !*synced : image ? image->busy || image->callback :
           direct.done != w.frames || direct.pending >= LX_SLOTS) {
        struct timespec now;
        if (clock_gettime(CLOCK_MONOTONIC,&now)) return 0;
        struct timespec timeout = {end.tv_sec-now.tv_sec,end.tv_nsec-now.tv_nsec};
        if (timeout.tv_nsec < 0) {
            timeout.tv_nsec += 1000000000;
            --timeout.tv_sec;
        }
        if (timeout.tv_sec < 0 || (!timeout.tv_sec && !timeout.tv_nsec) ||
            dispatch_timeout(w.display,w.queue,&timeout) < 0 || (!synced && w.failed)) return 0;
    }
    return 1;
}

static void vulkan_synced(void *ctx, void *callback, uint32_t time) {
    (void)callback;
    (void)time;
    *(int *)ctx = 1;
}

static int vulkan_sync(void *display, void *queue) {
    void *wrapper = wrap(display);
    if (!wrapper) return -1;
    set_queue(wrapper,queue);
    union arg args[] = {{.obj=NULL}};
    void *callback = marshal(wrapper,0,callback_interface,1,0,args);
    unwrap(wrapper);
    if (!callback) return -1;
    static void (*const listener[])(void *,void *,uint32_t) = {vulkan_synced};
    int synced = 0;
    int ok = !add_listener(callback,listener,&synced) && flush(display) >= 0 && vulkan_wait(&synced,NULL);
    drop(callback);
    return ok ? 0 : -1;
}

void *lx_vulkan_frame(void *display, void *surface, unsigned width, unsigned height, unsigned *slot) {
    if (!display || !surface || !slot || !width || !height || width > 8192 || height > 8192 ||
        (size_t)width*height*4 > (128u<<20) || vulkan_acquired || get_display(surface) != display) return NULL;
    if (vulkan_index == LX_CLIENT_WINDOWS) {
        if (!select_window(&vulkan_window)) return NULL;
        vulkan_index = active_window;
        vulkan_window = (struct wl_egl_window){.surface=surface,.width=(int)width,.height=(int)height};
        w.display = display;
        w.window = &vulkan_window;
        w.width = vulkan_window.width;
        w.height = vulkan_window.height;
        if (!setup(vulkan_sync)) w.failed = 1;
    }
    if (!activate(vulkan_index) || w.failed || w.display != display || vulkan_window.surface != surface ||
        w.frames == UINT32_MAX) return NULL;
    if (!w.frames || w.width != (int)width || w.height != (int)height) vulkan_first_frame = w.frames+1;
    w.width = vulkan_window.width = (int)width;
    w.height = vulkan_window.height = (int)height;
    struct lx_image *image = direct.images+direct.current;
    if (!vulkan_wait(NULL,image) || w.failed || image->busy || image->callback || direct.pending >= LX_SLOTS) {
        fprintf(stderr,"Vulkan slot %u blocked at frame %u (%ux%u), %u callbacks and %u releases\n",
                direct.current,w.frames,width,height,direct.done,direct.released);
        w.failed = 1;
        return NULL;
    }
    if (!make_buffer(image) || !image->pixels) {
        fprintf(stderr,"Vulkan slot %u could not allocate a %dx%d buffer\n",direct.current,w.width,w.height);
        w.failed = 1;
        return NULL;
    }
    *slot = direct.current;
    vulkan_acquired = 1;
    return image->pixels;
}

int lx_vulkan_present(void) {
    if (!vulkan_acquired || !activate(vulkan_index) || w.failed) return 0;
    vulkan_acquired = 0;
    struct lx_image *image = direct.images+direct.current;
    if (!vulkan_wait(NULL,NULL) || w.failed || image->busy || image->callback || !queue_image(image,1)) {
        w.failed = 1;
        return 0;
    }
    direct.current = (direct.current+1)%LX_SLOTS;
    return 1;
}

int lx_vulkan_close(void) {
    if (vulkan_index == LX_CLIENT_WINDOWS) return 1;
    if (!activate(vulkan_index)) return 0;
    if (w.frames) {
        if (vulkan_sync(w.display,w.queue) < 0) w.failed = 1;
        if (!w.failed && direct.pending) {
            unmap_window();
            if (vulkan_sync(w.display,w.queue) < 0) w.failed = 1;
        }
        if (direct.pending || direct.released != w.frames) w.failed = 1;
    }
    for (unsigned i=0; i<LX_SLOTS; ++i) {
        struct lx_image *image = direct.images+i;
        if (image->callback) drop(image->callback);
        if (!discard_buffer(image)) w.failed = 1;
    }
    if (w.shm) drop(w.shm);
    clear_queue();
    fprintf(stderr,"Wayland Vulkan %u submitted, %u released at %dx%d\n",w.frames,direct.released,w.width,w.height);
    int ok = !w.failed;
    windows[vulkan_index] = (struct window_state){0};
    vulkan_index = LX_CLIENT_WINDOWS;
    vulkan_first_frame = 0;
    vulkan_acquired = 0;
    vulkan_window = (struct wl_egl_window){0};
    return ok;
}
#endif

static EGLint get_error(void) {
    EGLint error = native_error();
    if (!platform_error) return error;
    error = platform_error;
    platform_error = 0;
    return error;
}

static EGLDisplay display(void *pointer) {
    if (!pointer || (w.display && w.display != pointer)) {
        platform_error = EGL_BAD_PARAMETER;
        return EGL_NO_DISPLAY;
    }
    if (!w.display) {
        w.native = native_display(NULL);
        if (w.native) w.display = pointer;
    }
    return w.native;
}

static EGLDisplay get_platform(EGLenum platform, void *pointer, const EGLint *attributes) {
    if (platform != EGL_PLATFORM_WAYLAND_EXT || (attributes && attributes[0] != EGL_NONE)) {
        platform_error = platform == EGL_PLATFORM_WAYLAND_EXT ? EGL_BAD_ATTRIBUTE : EGL_BAD_PARAMETER;
        return EGL_NO_DISPLAY;
    }
    EGLDisplay result = display(pointer);
    if (result) ++w.platform_display;
    return result;
}

static const char *query(EGLDisplay dpy,EGLint key) {
    if (dpy == EGL_NO_DISPLAY && key == EGL_EXTENSIONS)
        return "EGL_EXT_client_extensions EGL_EXT_platform_base EGL_EXT_platform_wayland";
    const char *raw = native_query(dpy,key);
    if (!raw || key != EGL_EXTENSIONS) return raw;
    static char filtered[8192];
    if (strlen(raw) >= sizeof filtered) return NULL;
    size_t length=0;
    static const char *const supported[] = {
        "EGL_KHR_create_context","EGL_KHR_surfaceless_context","EGL_KHR_no_config_context",
        "EGL_KHR_fence_sync","EGL_KHR_wait_sync","EGL_KHR_image_base",
        "EGL_KHR_gl_texture_2D_image","EGL_KHR_gl_renderbuffer_image"
    };
    while (*raw) {
        size_t n = strcspn(raw," ");
        for (size_t i=0; i<sizeof supported/sizeof supported[0]; ++i) {
            if (n == strlen(supported[i]) && !memcmp(raw,supported[i],n)) {
                if (length) filtered[length++] = ' ';
                memcpy(filtered+length,raw,n);
                length += n;
                break;
            }
        }
        raw += n;
        while (*raw == ' ') ++raw;
    }
    filtered[length]=0;
    return filtered;
}

static EGLBoolean attribute(EGLDisplay dpy, EGLConfig config, EGLint key, EGLint *value) {
    if (!config_attribute(dpy,config,key,value)) return EGL_FALSE;
    if (key == EGL_SURFACE_TYPE && (*value & EGL_PBUFFER_BIT)) *value |= EGL_WINDOW_BIT;
    return EGL_TRUE;
}

static int compatible(EGLDisplay dpy,EGLConfig config) {
    static const EGLint keys[] = {EGL_RED_SIZE,EGL_GREEN_SIZE,EGL_BLUE_SIZE,EGL_ALPHA_SIZE,EGL_SAMPLE_BUFFERS};
    for (size_t i=0; i<sizeof keys/sizeof keys[0]; ++i) {
        EGLint value;
        if (!config_attribute(dpy,config,keys[i],&value) ||
            value != (keys[i] == EGL_SAMPLE_BUFFERS ? 0 : 8)) return 0;
    }
    return 1;
}

static EGLBoolean choose(EGLDisplay dpy, const EGLint *requested, EGLConfig *configs, EGLint count, EGLint *found) {
    EGLint settings[65];
    if (dpy != w.native || !found || (configs && count < 0)) return EGL_FALSE;
    int n=0, types=0;
    while (requested && n < 64 && requested[n] != EGL_NONE) {
        settings[n] = requested[n];
        settings[n+1] = requested[n+1];
        if (requested[n] == EGL_SURFACE_TYPE) {
            types = 1;
            if (settings[n+1] & EGL_WINDOW_BIT)
                settings[n+1] = (settings[n+1] & ~EGL_WINDOW_BIT) | EGL_PBUFFER_BIT;
        }
        n += 2;
    }
    if (n == 64) return EGL_FALSE;
    if (!types) {
        settings[n++] = EGL_SURFACE_TYPE;
        settings[n++] = EGL_PBUFFER_BIT;
    }
    settings[n] = EGL_NONE;
    EGLint total;
    if (!native_config(dpy,settings,NULL,0,&total) || total < 0 || total > 4096) return EGL_FALSE;
    *found = 0;
    if (!total || (configs && !count)) return EGL_TRUE;
    EGLConfig *choices = calloc((size_t)total,sizeof *choices);
    if (!choices) return EGL_FALSE;
    EGLBoolean result = native_config(dpy,settings,choices,total,&total);
    if (result) {
        for (int i=0; i<total && (!configs || *found<count); ++i) {
            if (!compatible(dpy,choices[i])) continue;
            if (configs) configs[*found] = choices[i];
            ++*found;
        }
    }
    free(choices);
    return result;
}

static EGLSurface resolve(EGLSurface surface) {
#ifdef LINXNU_CLIENT_EGL
    for (unsigned i=0; i<LX_CLIENT_WINDOWS; ++i)
        if (surface && surface == windows[i].link.surface) return windows[i].link.shared;
#else
    if (surface && surface == w.surface)
        return direct.limit ? direct.images[direct.current].surface : w.shared;
#endif
    return surface;
}

static EGLSurface current(EGLint which) {
    EGLSurface surface = current_surface(which);
#ifdef LINXNU_CLIENT_EGL
    for (unsigned i=0; i<LX_CLIENT_WINDOWS; ++i)
        if (windows[i].link.surface && surface == windows[i].link.shared) return windows[i].link.surface;
#else
    if (w.surface && surface == resolve(w.surface)) return w.surface;
#endif
    return surface;
}

#ifdef LINXNU_TRACE_FAULT
static void GL_APIENTRY gl_notice(GLenum source, GLenum type, GLuint id, GLenum severity, GLsizei length,
                                  const GLchar *message, const void *data) {
    (void)source;
    (void)severity;
    (void)data;
    if (type == GL_DEBUG_TYPE_ERROR_KHR && length > 0)
        fprintf(stderr,"GLES validation %u %.*s\n",id,length < 300 ? length : 300,message);
}

static void watch_context(EGLContext context) {
    static _Thread_local EGLContext previous;
    if (!context || previous == context) return;
    previous = context;
    const char *extensions = (const char *)gl_string(GL_EXTENSIONS);
    if (!extensions || !strstr(extensions,"GL_KHR_debug")) return;
    PFNGLDEBUGMESSAGECALLBACKKHRPROC callback =
        (PFNGLDEBUGMESSAGECALLBACKKHRPROC)native_proc("glDebugMessageCallbackKHR");
    PFNGLENABLEPROC enable = dlsym(native.gles,"glEnable");
    if (!callback || !enable) return;
    callback(gl_notice,NULL);
    enable(GL_DEBUG_OUTPUT_KHR);
    enable(GL_DEBUG_OUTPUT_SYNCHRONOUS_KHR);
    fprintf(stderr,"GLES context validation active\n");
}
#endif

static EGLBoolean bind_surface(EGLDisplay display, EGLSurface draw, EGLSurface read, EGLContext context) {
    EGLBoolean bound = make_current(display,resolve(draw),resolve(read),context);
#ifdef LINXNU_TRACE_FAULT
    if (bound) watch_context(context);
#endif
    return bound;
}

static EGLBoolean inspect(EGLDisplay display, EGLSurface surface, EGLint field, EGLint *value) {
    return query_surface(display,resolve(surface),field,value);
}

static int allocate_images(void) {
#ifdef LINXNU_CLIENT_EGL
    size_t total = 0;
    for (unsigned i=0; i<LX_CLIENT_WINDOWS; ++i)
        if (windows[i].link.window) total += (size_t)windows[i].link.width*windows[i].link.height*4;
    if (total > (128u<<20)) return 0;
#endif
    const EGLint settings[] = {EGL_WIDTH,w.width,EGL_HEIGHT,w.height,EGL_NONE};
    if (direct.limit) return native_images(w.native,direct.config,settings);
    w.shared = native_surface(w.native,direct.config,settings);
    ++direct.generation;
    return w.shared != EGL_NO_SURFACE;
}

static int replace_images(struct wl_egl_window *window) {
    if (window != w.window || window->dx || window->dy || window->width <= 0 || window->height <= 0 ||
        window->width > 8192 || window->height > 8192 ||
        (size_t)window->width*window->height*4 > (128u<<20)) return 0;
    if (window->width == w.width && window->height == w.height) return 1;
    EGLContext context = get_context();
#ifdef LINXNU_CLIENT_EGL
    EGLSurface draw = current(EGL_DRAW), read = current(EGL_READ);
#endif
    if (context && !make_current(w.native,EGL_NO_SURFACE,EGL_NO_SURFACE,EGL_NO_CONTEXT)) return 0;
    if (direct.limit) {
        if (!destroy_images(0)) return 0;
    } else {
        if (!native_destroy(w.native,w.shared)) return 0;
        free(w.rgba);
        w.rgba = NULL;
        w.shared = EGL_NO_SURFACE;
#ifdef __APPLE__
        lx_metal_retire();
#endif
    }
    w.width = window->width;
    w.height = window->height;
    if (!allocate_images()) return 0;
#ifdef LINXNU_CLIENT_EGL
    return !context || bind_surface(w.native,draw,read,context);
#else
    return !context || bind_surface(w.native,w.surface,w.surface,context);
#endif
}

static void resize(struct wl_egl_window *window, void *private_data) {
#ifdef LINXNU_CLIENT_EGL
    if (!select_surface(private_data)) {
        lx_drop_connection();
        return;
    }
#endif
    if (private_data != &direct || w.failed || !replace_images(window)) {
        w.failed = 1;
        lx_drop_connection();
    }
}

static EGLSurface create(EGLDisplay dpy, EGLConfig config, struct wl_egl_window *window,const EGLint *attributes) {
    if (attributes && attributes[0] != EGL_NONE &&
        (attributes[0] != EGL_RENDER_BUFFER || attributes[1] != EGL_BACK_BUFFER || attributes[2] != EGL_NONE)) {
        platform_error = EGL_BAD_ATTRIBUTE;
        return EGL_NO_SURFACE;
    }
    if (dpy != w.native || !window || window->version != 3 ||
        window->width <= 0 || window->height <= 0 ||
        window->width > 8192 || window->height > 8192 || !window->surface ||
        get_display(window->surface) != w.display) return EGL_NO_SURFACE;
#ifdef LINXNU_CLIENT_EGL
    if (!select_window(window)) {
        platform_error = EGL_BAD_ALLOC;
        return EGL_NO_SURFACE;
    }
#else
    if (w.window) return EGL_NO_SURFACE;
#endif
    w.window = window;
    w.width = window->width;
    w.height = window->height;
    if ((size_t)w.width*w.height*4 > (128u<<20) || !setup(roundtrip)) return EGL_NO_SURFACE;
    if (window->private_data || window->resize) return EGL_NO_SURFACE;
    direct.config = config;
    if (!allocate_images()) return EGL_NO_SURFACE;
    if (direct.limit || SHM_SLOTS > 1) {
        w.surface = (EGLSurface)&direct;
        window->private_data = &direct;
        window->resize = resize;
    } else w.surface = w.shared;
    return w.surface;
}

static int measure, pipeline, required;

int lx_metal_required(void) {
    return required;
}
static struct interval {
    uint64_t total, peak;
    unsigned count;
} transfer_time, callback_time, commit_time, reuse_time;

static uint64_t stamp(void) {
    struct timespec now;
    if (!measure || clock_gettime(CLOCK_MONOTONIC,&now)) return 0;
    return (uint64_t)now.tv_sec*1000000000+now.tv_nsec;
}

static void sample(struct interval *phase, uint64_t start) {
    if (!start) return;
    uint64_t end = stamp();
    if (end < start) return;
    uint64_t elapsed = end-start;
    phase->total += elapsed;
    if (phase->peak < elapsed) phase->peak = elapsed;
    ++phase->count;
}

static void report_time(const char *name, struct interval phase) {
    if (!phase.count) return;
    fprintf(stderr,"Wayland %s %u calls, %.1f us mean, %.1f us peak\n",name,phase.count,
            (double)phase.total/phase.count/1000,(double)phase.peak/1000);
}

static int wait_previous(void) {
    if (w.failed) return 0;
    if (direct.done == w.frames && direct.pending < LX_SLOTS) return 1;
    uint64_t begin = stamp();
    while (!w.failed && (direct.done < w.frames || direct.pending >= LX_SLOTS))
        if (dispatch(w.display,w.queue) < 0) return 0;
    sample(&callback_time,begin);
    return !w.failed;
}

static EGLBoolean fail_frame(void) {
    if (!w.failed) fprintf(stderr,"Cannot submit Wayland EGL frame %u\n",w.frames+1);
    w.failed = 1;
    lx_drop_connection();
    if (w.display && w.queue) roundtrip(w.display,w.queue);
    return EGL_FALSE;
}

static EGLBoolean swap(EGLDisplay dpy,EGLSurface surface) {
#ifdef LINXNU_CLIENT_EGL
    if (!select_surface(surface) || current_surface(EGL_DRAW) != w.shared) return fail_frame();
#endif
    if (dpy != w.native || surface != w.surface || !w.surface || w.failed ||
        w.width != w.window->width || w.height != w.window->height) return fail_frame();
    if (!w.frames) {
        const char *renderer = (const char *)gl_string(GL_RENDERER);
        if (!renderer) return fail_frame();
#ifdef __APPLE__
        if (!strstr(renderer,"ANGLE Metal Renderer")) return fail_frame();
#endif
        fprintf(stderr,"Wayland GLES renderer %s\n",renderer);
    }
    if (direct.limit) return present_image() ? EGL_TRUE : fail_frame();
    unsigned slots = SHM_SLOTS;
    if (pipeline) {
        if ((size_t)w.width*w.height*4 <= (128u<<20)/2) slots = LX_CLIENT_SLOTS;
        direct.current %= slots;
        for (unsigned i=0; i<LX_CLIENT_SLOTS; ++i) {
            struct lx_image *old = direct.images+i;
            if (old->buffer && !old->busy && !old->callback &&
                (old->width != w.width || old->height != w.height || i >= slots) &&
                !release_buffer(old)) return fail_frame();
        }
    }
    struct lx_image *image = direct.images+direct.current;
    if (pipeline && (image->busy || image->callback)) {
        uint64_t blocked = stamp();
        while (!w.failed && (image->busy || image->callback))
            if (dispatch(w.display,w.queue) < 0) return fail_frame();
        sample(&reuse_time,blocked);
    }
    if (w.failed || image->busy || image->callback || !make_buffer(image)) return fail_frame();
    uint64_t start = stamp();
    unsigned char *dst = image->pixels;
#ifdef __APPLE__
    unsigned char *verify = NULL;
    if (!w.frames && !required) {
        verify = malloc((size_t)w.width*w.height*4);
        if (!verify) return fail_frame();
        read_pixels(0,0,w.width,w.height,GL_RGBA,GL_UNSIGNED_BYTE,verify);
    }
    int sync = 0;
#ifdef LINXNU_WESTON_CLIENT
    sync = lx_metal_signal_pool(w.native,dst);
    if (!w.frames && sync >= 0)
        fprintf(stderr,"Weston transfer sync %s\n",sync ? "Metal shared event" : "glFinish");
#elif defined(LINXNU_CLIENT_EGL)
    if (lx_client_transfer()) {
        sync = lx_metal_signal_pool(w.native,dst);
        if (!w.frames && sync >= 0)
            fprintf(stderr,LX_EGL_SOURCE " transfer sync %s\n",sync ? "Metal shared event" : "glFinish");
    }
#endif
    if (!sync) finish();
    int ok = sync >= 0 && gl_error() == GL_NO_ERROR && lx_metal_transfer(dst,verify,w.width,w.height);
    free(verify);
    if (!ok) return fail_frame();
#else
    if (!read_frame(dst)) return fail_frame();
#endif
    sample(&transfer_time,start);
    int ready = !pipeline || wait_previous();
#if defined(__APPLE__) && (defined(LINXNU_WESTON_CLIENT) || defined(LINXNU_CLIENT_EGL))
    if (!lx_metal_export_complete()) return fail_frame();
#endif
    if (!ready) return fail_frame();
    start = stamp();
    if (!queue_image(image,SHM_SLOTS > 1)) return fail_frame();
    sample(&commit_time,start);
    w.submitted_bytes += (size_t)w.width*w.height*4;
    direct.current = (direct.current+1)%slots;
    if (SHM_SLOTS == 1) {
        if (roundtrip(w.display,w.queue) < 0 || image->busy) return fail_frame();
    } else if (!pipeline) {
        start = stamp();
        while (!w.failed && (image->callback || direct.images[direct.current].busy)) {
            if (dispatch(w.display,w.queue) < 0) return fail_frame();
        }
        sample(&callback_time,start);
    }
    if (w.failed) return fail_frame();
    w.window->attached_width = w.width;
    w.window->attached_height = w.height;
    return EGL_TRUE;
}

#ifdef LINXNU_CLIENT_EGL
static unsigned retire_callback(void) {
    if (!pipeline || w.failed || !w.frames || direct.pending || direct.released != w.frames ||
        direct.done != w.frames-1) return 0;
    for (unsigned i=0; i<LX_CLIENT_SLOTS; ++i) {
        struct lx_image *image = direct.images+i;
        if (!image->callback || image->busy || image->sequence != w.frames) continue;
        drop(image->callback);
        image->callback = NULL;
        return 1;
    }
    return 0;
}
#endif

static EGLBoolean destroy(EGLDisplay dpy,EGLSurface surface) {
#ifdef LINXNU_CLIENT_EGL
    if (!select_surface(surface)) return native_destroy(dpy,surface);
#endif
    if (dpy != w.native || surface != w.surface || !w.surface) return EGL_FALSE;
    if (direct.limit) return destroy_images(1);
    if (SHM_SLOTS > 1) {
        unsigned cancelled = 0;
#ifdef LINXNU_CLIENT_EGL
        if (pipeline && direct.done != w.frames && roundtrip(w.display,w.queue) < 0) w.failed = 1;
#else
        if (pipeline && !wait_previous()) w.failed = 1;
#endif
        unmap_window();
        if (roundtrip(w.display,w.queue) < 0 || direct.pending) w.failed = 1;
#ifdef LINXNU_CLIENT_EGL
        cancelled = retire_callback();
#endif
        if (direct.done + cancelled != w.frames) w.failed = 1;
#ifdef LINXNU_WESTON_CLIENT
        fprintf(stderr,"Weston EGL submitted %llu BGRA bytes\n",w.submitted_bytes);
#elif defined(LINXNU_CLIENT_EGL)
        if (lx_client_transfer())
            fprintf(stderr,LX_EGL_SOURCE " EGL submitted %llu BGRA bytes, %u frames at %dx%d\n",
                    w.submitted_bytes,w.frames,w.width,w.height);
#endif
        report_time("buffer transfer",transfer_time);
        report_time(pipeline ? "prior callback wait" : "current callback wait",callback_time);
        report_time("frame commit",commit_time);
        report_time("buffer reuse wait",reuse_time);
        fprintf(stderr,"Wayland EGL shared buffers %u submitted, %u released, %u callbacks, %u peak in flight, "
                       "%u cancelled on unmap\n",w.frames,direct.released,direct.done,direct.peak,cancelled);
    }
    for (unsigned i=0; i<LX_CLIENT_SLOTS; ++i)
        if (!release_buffer(direct.images+i)) w.failed = 1;
    if (w.shm) drop(w.shm);
    clear_queue();
    free(w.rgba);
    w.rgba = NULL;
    w.window->private_data = NULL;
    w.window->resize = NULL;
    w.window = NULL;
    w.surface = EGL_NO_SURFACE;
    if (direct.generation > 1) fprintf(stderr,"Wayland EGL shared buffers at %u negotiated sizes\n",direct.generation);
    EGLBoolean result = native_destroy(dpy,w.shared);
#ifdef LINXNU_CLIENT_EGL
    if (!result || direct.released != w.frames) w.failed = 1;
    completed += w.frames;
    w.shared = EGL_NO_SURFACE;
#ifdef __APPLE__
    lx_metal_retire();
#endif
#endif
    return result;
}

static EGLSurface create_window(EGLDisplay dpy, EGLConfig config, void *window, const EGLint *attributes) {
    EGLSurface result = create(dpy,config,window,attributes);
    if (result) ++w.platform_window;
    return result;
}

static EGLSurface create_pixmap(EGLDisplay dpy, EGLConfig config, void *pixmap, const EGLint *attributes) {
    (void)dpy;
    (void)config;
    (void)pixmap;
    (void)attributes;
    platform_error = EGL_BAD_NATIVE_PIXMAP;
    return EGL_NO_SURFACE;
}

static EGLSurface legacy_pixmap(EGLDisplay dpy, EGLConfig config, EGLNativePixmapType pixmap, const EGLint *attrs) {
    (void)pixmap;
    return create_pixmap(dpy,config,NULL,attrs);
}

#ifdef __APPLE__
static PFNGLBLITFRAMEBUFFERANGLEPROC native_blit;
static PFNGLTEXSUBIMAGE3DOESPROC native_subimage;
static PFNGLCOMPRESSEDTEXSUBIMAGE3DOESPROC native_compressed;
static PFNGLCOPYIMAGESUBDATAOESPROC native_copy;

union linux_slot { uint64_t word; GLint i; GLenum u; };

static void blit(GLint sx0, GLint sy0, GLint sx1, GLint sy1, GLint dx0, GLint dy0, GLint dx1, GLint dy1,
                 union linux_slot mask, GLenum filter) {
    native_blit(sx0,sy0,sx1,sy1,dx0,dy0,dx1,dy1,mask.u,filter);
}

static void subimage(GLenum target, GLint level, GLint x, GLint y, GLint z, GLsizei width, GLsizei height,
                     GLsizei depth, union linux_slot format, GLenum type, const void *pixels) {
    native_subimage(target,level,x,y,z,width,height,depth,format.u,type,pixels);
}

static void compressed(GLenum target, GLint level, GLint x, GLint y, GLint z, GLsizei width, GLsizei height,
                       GLsizei depth, union linux_slot format, GLsizei size, const void *data) {
    native_compressed(target,level,x,y,z,width,height,depth,format.u,size,data);
}

static void copy_image(GLuint src, GLenum source, GLint level, GLint sx, GLint sy, GLint sz, GLuint dst, GLenum dest,
                       union linux_slot dstlevel, union linux_slot dx, union linux_slot dy, union linux_slot dz,
                       union linux_slot width, union linux_slot height, GLsizei depth) {
    native_copy(src,source,level,sx,sy,sz,dst,dest,dstlevel.i,dx.i,dy.i,dz.i,width.i,height.i,depth);
}
#endif

#if !defined(__APPLE__) || defined(PACKAGED_WAYLAND) || defined(LINXNU_WINIT) || defined(LINXNU_DESKTOP_COMMANDS)
static int gl_extension(const char *name) {
    const char *list = (const char *)gl_string(GL_EXTENSIONS);
    size_t size = strlen(name);
    if (!list) return 0;
    while (*list) {
        size_t n = strcspn(list," ");
        if (n == size && !memcmp(list,name,n)) return 1;
        list += n;
        while (*list == ' ') ++list;
    }
    return 0;
}

#endif

#if defined(LINXNU_WINIT) || defined(LINXNU_DESKTOP_COMMANDS)
static int native_border(void) {
    const char *version = (const char *)gl_string(GL_VERSION);
    return (version && !strncmp(version,"OpenGL ES 3.2",13)) ||
           gl_extension("GL_EXT_texture_border_clamp") || gl_extension("GL_OES_texture_border_clamp");
}
#endif

#ifdef LINXNU_DESKTOP_COMMANDS
extern int gtk_active __asm__("_lx_gtk_active");
static void (*native_sampler)(GLuint,GLenum,GLint);

static void gtk_sampler(GLuint sampler, GLenum pname, GLint value) {
    if (value == 0x812d && (pname == GL_TEXTURE_WRAP_S || pname == GL_TEXTURE_WRAP_T) && !native_border())
        value = GL_CLAMP_TO_EDGE;
    native_sampler(sampler,pname,value);
}
#endif

#if defined(PACKAGED_WAYLAND) || defined(LINXNU_WINIT)
static PFNGLSHADERSOURCEPROC native_shader;

#ifdef LINXNU_WINIT
static PFNGLTEXPARAMETERIPROC native_parameter;
static EGLContext resize_context;

static void texture_parameter(GLenum target, GLenum pname, GLint value) {
    if (value == 0x812d && target == GL_TEXTURE_2D &&
        (pname == GL_TEXTURE_WRAP_S || pname == GL_TEXTURE_WRAP_T) &&
        resize_context && get_context() == resize_context) value = GL_CLAMP_TO_EDGE;
    native_parameter(target,pname,value);
}

static int resize_shader(GLuint shader, const char *source, GLint length) {
    static const char main_function[] = "vec4 resize_color(vec3 coords_curr_geo, vec3 size_curr_geo)";
    static const char previous[] = "texture2D(niri_tex_prev, coords_tex_prev.st)";
    static const char next[] = "texture2D(niri_tex_next, coords_tex_next.st)";
    static const char weights[] =
        "float lx_border(vec2 uv, mat3 tex, mat3 geo) {\n"
        "    vec2 span = vec2(tex[0][0]*geo[0][0], tex[1][1]*geo[1][1]);\n"
        "    vec2 pixels = niri_curr_geo_size * niri_scale / span;\n"
        "    vec2 edge = clamp(min(uv, 1.0 - uv) * pixels + 0.5, 0.0, 1.0);\n"
        "    return edge.x * edge.y;\n"
        "}\n";
    static const char before[] =
        " * lx_border(coords_tex_prev.st, niri_geo_to_tex_prev, niri_curr_geo_to_prev_geo)";
    static const char after[] =
        " * lx_border(coords_tex_next.st, niri_geo_to_tex_next, niri_curr_geo_to_next_geo)";
    if (length <= 0 || length > 65536 || !native_parameter) return 0;
    char *copy = malloc((size_t)length + 1);
    if (!copy) return 0;
    memcpy(copy,source,(size_t)length);
    copy[length] = 0;
    const char *function = strstr(copy,main_function);
    const char *a = function ? strstr(function,previous) : NULL;
    const char *b = a ? strstr(a,next) : NULL;
    int valid = b && strstr(copy,"uniform vec2 niri_curr_geo_size;") &&
                strstr(copy,"uniform float niri_scale;") &&
                strstr(copy,"uniform mat3 niri_curr_geo_to_prev_geo;") &&
                strstr(copy,"uniform mat3 niri_curr_geo_to_next_geo;");
    if (valid) {
        a += sizeof previous - 1;
        b += sizeof next - 1;
        const GLchar *parts[] = {copy,weights,function,before,a,after,b};
        const GLint sizes[] = {(GLint)(function-copy),sizeof weights-1,(GLint)(a-function),sizeof before-1,
                               (GLint)(b-a),sizeof after-1,(GLint)(copy+length-b)};
        native_shader(shader,7,parts,sizes);
        if (!resize_context) fprintf(stderr,"Niri resize shader using transparent texture borders\n");
        resize_context = get_context();
    }
    free(copy);
    return valid;
}
#endif

static void shader_source(GLuint shader, GLsizei count, const GLchar *const *source, const GLint *length) {
    static const char prefix[] = "#version 100\n\n#define EXTERNAL\n";
    static const char debug[] = "#define DEBUG_FLAGS\n";
    static const char branch[] = "\n\n#if defined(EXTERNAL)\n#extension GL_OES_EGL_image_external : require\n#endif\n"
                                 "\nprecision highp float;\n#if defined(EXTERNAL)\nuniform samplerExternalOES tex;\n"
                                 "#else\nuniform sampler2D tex;\n#endif\n";
    if (count == 1 && source && *source && length && *length >= (GLint)(sizeof prefix-1) &&
        !memcmp(*source,prefix,sizeof prefix-1)) {
        const GLchar *body = *source+sizeof prefix-1;
        size_t remaining = (size_t)*length-(sizeof prefix-1);
        size_t flags = remaining >= sizeof debug-1 && !memcmp(body,debug,sizeof debug-1) ? sizeof debug-1 : 0;
        if (remaining-flags >= sizeof branch-1 && !memcmp(body+flags,branch,sizeof branch-1) &&
            !gl_extension("GL_OES_EGL_image_external")) {
            const GLchar *parts[] = {*source,body};
            const GLint sizes[] = {sizeof "#version 100\n\n"-1,(GLint)remaining};
            if (!w.fallback++) fprintf(stderr,"Wayland GLES using sampler2D without GL_OES_EGL_image_external\n");
            native_shader(shader,2,parts,sizes);
            return;
        }
    }
#ifdef LINXNU_WINIT
    if (count == 1 && source && *source && length && *length >= 13 &&
        !memcmp(*source,"#version 100\n",13) && !native_border() &&
        resize_shader(shader,*source,*length)) return;
#endif
    native_shader(shader,count,source,length);
}
#endif

static __eglMustCastToProperFunctionPointerType lookup(const char *name) {
    return lx_egl_resolve(name);
}

#ifdef LINXNU_WINIT
static PFNGLTEXIMAGE2DPROC native_image;
static PFNGLTEXSUBIMAGE2DPROC native_update;
static PFNGLDELETETEXTURESPROC native_delete;
static int uploads;
static unsigned snapshots, native_uploads, checked, pools;
static unsigned long long uploaded_bytes;
static _Thread_local struct upload_texture {
    EGLContext context;
    GLuint name;
    GLsizei width, height;
} tracked[16];

#ifdef __APPLE__
static _Thread_local GLenum saved_error;

static GLenum upload_error(void) {
    if (!saved_error) return gl_error();
    GLenum error = saved_error;
    saved_error = GL_NO_ERROR;
    return error;
}

static int bind_snapshot(struct desktop_pixels view, GLsizei width, GLsizei height) {
    PFNEGLDESTROYIMAGEKHRPROC drop_image = lx_egl_resolve("eglDestroyImageKHR");
    PFNGLEGLIMAGETARGETTEXTURE2DOESPROC bind_image = lx_egl_resolve("glEGLImageTargetTexture2DOES");
    EGLint previous = native_error();
    if (previous != EGL_SUCCESS && !platform_error) platform_error = previous;
    if (!saved_error) saved_error = gl_error();
    if (saved_error || !bind_image || !drop_image || !gl_extension("GL_OES_EGL_image")) {
        munmap(view.alias,view.span);
        return 0;
    }
    EGLImageKHR image = lx_metal_snapshot(w.native,view.peer,view.alias,view.span,width,height,view.first && !required);
    if (!image) {
        fprintf(stderr,"Niri Metal snapshot unavailable (EGL %#x)\n",native_error());
        return 0;
    }
    bind_image(GL_TEXTURE_2D,image);
    GLenum error = gl_error();
    if (!drop_image(w.native,image)) {
        fprintf(stderr,"Niri image release failed (EGL %#x)\n",native_error());
        w.failed = 1;
    }
    if (error) {
        desktop_wayland_complete(view.peer);
        fprintf(stderr,"Niri image import failed (GL %#x)\n",error);
    }
    return error == GL_NO_ERROR;
}
#endif

static int snapshot(GLint internal, GLsizei width, GLsizei height, GLenum format, GLenum type,
                    const void *data, int update) {
    EGLContext context = get_context();
    if (!context) return 0;
    GLint name = 0;
    get_integer(GL_TEXTURE_BINDING_2D,&name);
    if (!name) return 0;
    struct upload_texture *t = &tracked[(GLuint)name%16];
    if (!update) *t = (struct upload_texture){0};
    if (!data || width <= 0 || height <= 0 || width > 8192 || height > 8192 ||
        internal != GL_BGRA_EXT || format != GL_BGRA_EXT || type != GL_UNSIGNED_BYTE) return 0;
    size_t bytes = (size_t)width*height*4;
    if (bytes > (128u<<20)) return 0;
    if (update && (t->context != context || t->name != (GLuint)name ||
                   t->width != width || t->height != height)) return 0;
    const char *version = (const char *)gl_string(GL_VERSION);
    if (!version || strncmp(version,"OpenGL ES 3.",12)) return 0;
    GLint pbo = -1, row = 0, skip_x = -1, skip_y = -1, alignment = 0;
    enum { UNPACK_BUFFER = 0x88ef, ROW_LENGTH = 0x0cf2, SKIP_PIXELS = 0x0cf4, SKIP_ROWS = 0x0cf3 };
    get_integer(UNPACK_BUFFER,&pbo);
    get_integer(ROW_LENGTH,&row);
    get_integer(SKIP_PIXELS,&skip_x);
    get_integer(SKIP_ROWS,&skip_y);
    get_integer(GL_UNPACK_ALIGNMENT,&alignment);
    if (pbo || row != width || skip_x || skip_y || alignment != 4) return 0;
    struct desktop_pixels view;
    if (!desktop_wayland_pixels(data,bytes,&view)) return 0;
    if (view.first) ++pools;
#ifdef __APPLE__
    int ok = bind_snapshot(view,width,height);
#else
    int ok = !memcmp(view.alias,data,bytes);
    if (munmap(view.alias,view.span)) ok = 0;
#endif
    if (!ok) {
        ++native_uploads;
        uploads = -1;
        return 0;
    }
    if (!update) *t = (struct upload_texture){context,(GLuint)name,width,height};
    if (view.first && !required) {
        ++checked;
        fprintf(stderr,"Niri verified BGRA pool %dx%d\n",width,height);
    }
    uploaded_bytes += bytes;
#ifdef __APPLE__
    ++snapshots;
    return 1;
#else
    ++native_uploads;
    return 0;
#endif
}

static int rejected_frame(const void *data) {
    if (!required || !data || !desktop_wayland_frame(data)) return 0;
    fputs("Niri could not import a registered Metal frame\n",stderr);
    w.failed = 1;
    return 1;
}

static void upload_image(GLenum target, GLint level, GLint internal, GLsizei width, GLsizei height,
                         GLint border, GLenum format, GLenum type, const void *data) {
    if (uploads > 0 && target == GL_TEXTURE_2D && !level && !border &&
        snapshot(internal,width,height,format,type,data,0)) return;
    if (rejected_frame(data)) return;
    native_image(target,level,internal,width,height,border,format,type,data);
}

static void upload_update(GLenum target, GLint level, GLint x, GLint y, GLsizei width, GLsizei height,
                          GLenum format, GLenum type, const void *data) {
    if (uploads > 0 && target == GL_TEXTURE_2D && !level && !x && !y &&
        snapshot(GL_BGRA_EXT,width,height,format,type,data,1)) return;
    if (rejected_frame(data)) return;
    native_update(target,level,x,y,width,height,format,type,data);
}

static void delete_textures(GLsizei count, const GLuint *names) {
    for (GLsizei i=0; i<count; ++i) {
        struct upload_texture *t = &tracked[names[i]%16];
        if (t->name == names[i]) *t = (struct upload_texture){0};
    }
    native_delete(count,names);
}
#endif

void *lx_egl_resolve(const char *name) {
#ifdef LINXNU_DESKTOP_COMMANDS
    if (gtk_active && native_proc && name && !strcmp(name,"glSamplerParameteri")) {
        native_sampler = (void (*)(GLuint,GLenum,GLint))native_proc(name);
        return native_sampler ? gtk_sampler : NULL;
    }
#endif
#ifdef LINXNU_WINIT
    if (name && !strcmp(name,"glTexParameteri") && native_parameter) return texture_parameter;
#ifdef __APPLE__
    if (uploads && !strcmp(name,"glGetError")) return upload_error;
#endif
    if (uploads > 0) {
        if (!strcmp(name,"glTexImage2D")) return upload_image;
        if (!strcmp(name,"glTexSubImage2D")) return upload_update;
        if (!strcmp(name,"glDeleteTextures")) return delete_textures;
    }
#endif
    if (!name || !native_proc) return NULL;
    static const struct {
        const char *name;
        void *entry;
    } methods[] = {
        {"eglGetProcAddress",lookup},{"eglGetError",get_error},{"eglQueryString",query},
        {"eglGetDisplay",display},{"eglGetPlatformDisplayEXT",get_platform},
        {"eglChooseConfig",choose},{"eglGetConfigAttrib",attribute},
        {"eglCreateWindowSurface",create},{"eglCreatePlatformWindowSurfaceEXT",create_window},
        {"eglCreatePlatformPixmapSurfaceEXT",create_pixmap},{"eglCreatePixmapSurface",legacy_pixmap},
        {"eglDestroySurface",destroy},
        {"eglMakeCurrent",bind_surface},{"eglGetCurrentSurface",current},
        {"eglQuerySurface",inspect},{"eglSwapBuffers",swap}
    };
    for (size_t i=0; i<sizeof methods/sizeof methods[0]; ++i)
        if (!strcmp(name,methods[i].name)) return methods[i].entry;
    static const char *const allowed[] = {
#ifdef LINXNU_CLIENT_EGL
        "eglCreatePbufferSurface",
#endif
        "eglInitialize","eglTerminate","eglGetConfigs","eglBindAPI","eglQueryAPI",
        "eglCreateContext","eglDestroyContext","eglGetCurrentContext","eglGetCurrentDisplay",
        "eglQueryContext","eglReleaseThread","eglSwapInterval","eglWaitClient","eglWaitGL",
        "eglCreateSync","eglDestroySync","eglClientWaitSync","eglGetSyncAttrib","eglWaitSync",
        "eglCreateImage","eglDestroyImage","eglCreateImageKHR","eglDestroyImageKHR",
        "eglCreateSyncKHR","eglDestroySyncKHR","eglClientWaitSyncKHR","eglGetSyncAttribKHR","eglWaitSyncKHR"
    };
    for (size_t i=0; i<sizeof allowed/sizeof allowed[0]; ++i) {
        if (strcmp(name,allowed[i])) continue;
        void *address = dlsym(native.egl,name);
        if (address) return address;
        return native_proc(name);
    }
#ifdef __APPLE__
    if (!strcmp(name,"glBlitFramebuffer")) return native_blit ? blit : NULL;
    if (!strcmp(name,"glTexSubImage3D")) return native_subimage ? subimage : NULL;
    if (!strcmp(name,"glCompressedTexSubImage3D")) return native_compressed ? compressed : NULL;
    if (!strcmp(name,"glCopyImageSubData")) return native_copy ? copy_image : NULL;
#endif
#if defined(PACKAGED_WAYLAND) || defined(LINXNU_WINIT)
    if (!strcmp(name,"glShaderSource")) return native_shader ? shader_source : NULL;
    if (!strcmp(name,"glDebugMessageCallback") && get_context() && gl_extension("GL_KHR_debug")) {
        void *callback = native_proc("glDebugMessageCallbackKHR");
        if (callback) return callback;
    }
#endif
    if (!strncmp(name,"gl",2) && name[2]>='A' && name[2]<='Z' && name[2]!='X')
        return native_proc(name);
    return NULL;
}

#if !defined(PACKAGED_WAYLAND) && !defined(LINXNU_WINIT) && !defined(LINXNU_CLIENT_EGL)
extern void *imports[64] __asm__("_lx_imports");
extern const char names[] __asm__("_lx_names");
extern const uint32_t count __asm__("_lx_count");

#endif

int lx_egl_open(struct lx_library lib, void *platform, void *pbuffer) {
    if (!lib.egl || !lib.gles) return 0;
    native = lib;
    const char *tracking = getenv("LINXNU_METAL_UPLOAD");
    measure = tracking && !strcmp(tracking,"verify");
    required = tracking && !strcmp(tracking,"required");
#if !defined(__APPLE__) || (!defined(LINXNU_WINIT) && !defined(LINXNU_CLIENT_EGL))
    if (required) return 0;
#endif
#if defined(LINXNU_WESTON_CLIENT) || (defined(LINXNU_CLIENT_EGL) && !defined(__APPLE__))
    const char *schedule = getenv("LINXNU_METAL_PIPELINE");
    const char *copy = getenv("LINXNU_METAL_SHM");
    pipeline = measure && schedule && !strcmp(schedule,"1") && (!copy || strcmp(copy,"cpu"));
#ifdef LINXNU_CLIENT_EGL
    if (!measure) pipeline = 1;
#endif
#elif defined(LINXNU_CLIENT_EGL)
    pipeline = required;
#endif
    native_proc = dlsym(lib.egl,"eglGetProcAddress");
    config_attribute = dlsym(lib.egl,"eglGetConfigAttrib");
    current_surface = dlsym(lib.egl,"eglGetCurrentSurface");
    native_error = dlsym(lib.egl,"eglGetError");
    if (!native_proc || !config_attribute || !current_surface || !native_error) return 0;
    native_display = platform ? platform : dlsym(lib.egl,"eglGetDisplay");
    native_config = dlsym(lib.egl,"eglChooseConfig");
    native_surface = pbuffer ? pbuffer : dlsym(lib.egl,"eglCreatePbufferSurface");
    native_destroy = dlsym(lib.egl,"eglDestroySurface");
    native_query = dlsym(lib.egl,"eglQueryString");
    read_pixels = dlsym(lib.gles,"glReadPixels");
    gl_string = dlsym(lib.gles,"glGetString");
    gl_error = dlsym(lib.gles,"glGetError");
    finish = dlsym(lib.gles,"glFinish");
#ifdef __APPLE__
    native_blit = dlsym(lib.gles,"glBlitFramebuffer");
    native_subimage = dlsym(lib.gles,"glTexSubImage3D");
    native_compressed = dlsym(lib.gles,"glCompressedTexSubImage3D");
    native_copy = dlsym(lib.gles,"glCopyImageSubData");
#endif
#if defined(PACKAGED_WAYLAND) || defined(LINXNU_WINIT)
    native_shader = dlsym(lib.gles,"glShaderSource");
#endif
    make_current = dlsym(lib.egl,"eglMakeCurrent");
    get_context = dlsym(lib.egl,"eglGetCurrentContext");
    query_surface = dlsym(lib.egl,"eglQuerySurface");
    if (!make_current || !get_context || !query_surface) return 0;
#if !defined(__APPLE__) || defined(LINXNU_WINIT)
    get_integer = dlsym(lib.gles,"glGetIntegerv");
#endif
#ifdef LINXNU_WINIT
    native_parameter = dlsym(lib.gles,"glTexParameteri");
    resize_context = EGL_NO_CONTEXT;
    const char *mode = getenv("LINXNU_METAL_UPLOAD");
    const char *forced = getenv("LINXNU_METAL_SHM");
    if (mode && (required || measure) && (!forced || strcmp(forced,"cpu"))) {
        native_image = dlsym(lib.gles,"glTexImage2D");
        native_update = dlsym(lib.gles,"glTexSubImage2D");
        native_delete = dlsym(lib.gles,"glDeleteTextures");
        uploads = get_integer && native_image && native_update && native_delete;
    }
    if (required && !uploads) return 0;
#endif
#ifndef __APPLE__
    create_context = dlsym(lib.egl,"eglCreateContext");
    destroy_context = dlsym(lib.egl,"eglDestroyContext");
    release_thread = dlsym(lib.egl,"eglReleaseThread");
    pixel_store = dlsym(lib.gles,"glPixelStorei");
    bind_buffer = dlsym(lib.gles,"glBindBuffer");
    if (!create_context || !destroy_context || !release_thread || !get_integer || !pixel_store || !bind_buffer) return 0;
#endif
    return native_display && native_config && native_surface && native_destroy && native_query &&
           read_pixels && gl_string && gl_error && finish;
}

#if !defined(PACKAGED_WAYLAND) && !defined(LINXNU_WINIT) && !defined(LINXNU_CLIENT_EGL)
int lx_egl_init(struct lx_library lib, void *platform, void *pbuffer) {
    if (!lx_egl_open(lib,platform,pbuffer) || !lx_bind(lib,display,NULL)) return 0;
    const char *name=names;
    for (uint32_t i=0; i<count; ++i) {
        if (!strncmp(name,"egl",3) && !(imports[i] = lx_egl_resolve(name))) return 0;
        name += strlen(name)+1;
    }
    return 1;
}
#endif

int lx_egl_ok(void) {
#ifdef LINXNU_WINIT
    if (required) {
        fprintf(stderr,"Niri Metal transfers %u snapshots, %u pools, %llu BGRA bytes\n",
                snapshots,pools,uploaded_bytes);
        if (uploads <= 0 || !snapshots || !pools || checked || native_uploads) return 0;
    } else if (uploads)
        fprintf(stderr,"Niri shared uploads %u Metal snapshots, %u native uploads, %u/%u pools verified, %llu bytes matched\n",
                snapshots,native_uploads,checked,pools,uploaded_bytes);
#endif
    if (w.platform_display && w.platform_window)
        fprintf(stderr,"EGL_EXT_platform_wayland display and window via eglGetProcAddress\n");
#ifdef LINXNU_CLIENT_EGL
    for (unsigned i=0; i<LX_CLIENT_WINDOWS; ++i)
        if (windows[i].link.failed || windows[i].link.window || windows[i].link.surface) return 0;
    return completed != 0;
#else
    return !w.failed && !w.surface && w.frames;
#endif
}
#endif
