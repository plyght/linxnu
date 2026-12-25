#ifdef PACKAGED_WAYLAND
#define _GNU_SOURCE
#include "egl.h"
#include "server.h"
#include <EGL/egl.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <unistd.h>

static int fd = -1;
static size_t bytes;
static void *area;
static int direct, failed;
static unsigned frames, limit = 3;
static pthread_t worker;
static struct lx_output output;

int lx_frame_pool(size_t size, void **out) {
    if (direct || fd >= 0 || !size || size > 128u<<20 || !out) return -1;
    fd = memfd_create("egl",MFD_CLOEXEC);
    if (fd < 0 || ftruncate(fd,(off_t)size)) return -1;
    area = mmap(NULL,size,PROT_READ|PROT_WRITE,MAP_SHARED,fd,0);
    if (area == MAP_FAILED) return -1;
    *out = area;
    bytes = size;
    return fd;
}

int lx_release_pool(int n) {
    if (n != fd || n < 0 || munmap(area,bytes) || close(n)) return -1;
    fd = -1;
    return 0;
}

void lx_drop_connection(void) {
    fputs("Wayland adapter failure\n",stderr);
    _exit(70);
}

static int allowed(void *context, int n) {
    (void)context;
    char path[64], link[256];
    int count = snprintf(path,sizeof path,"/proc/self/fd/%d",n);
    if (count < 0 || count >= (int)sizeof path || fcntl(n,F_GET_SEALS) < 0) return 0;
    return readlink(path,link,sizeof link) >= 7 && !memcmp(link,"/memfd:",7);
}

static uint32_t key(void *context) {
    (void)context;
    return 0;
}

static uint32_t stamp(void *context) {
    (void)context;
    return frames*1000/60;
}

static int present(void *context, const struct lx_frame *frame) {
    (void)context;
    const uint32_t *pixels = lx_egl_capture(frame->image);
    size_t count = (size_t)frame->width*frame->height;
    uint32_t header[] = {frame->width,frame->height,frame->format,frame->scale};
    if (!pixels || fwrite(header,sizeof header,1,stdout) != 1 || fwrite(pixels,4,count,stdout) != count ||
        fflush(stdout)) return -1;
    return ++frames == limit;
}

static void *serve(void *context) {
    (void)context;
    failed = lx_serve(STDIN_FILENO,&output);
    if (failed) lx_drop_connection();
    return NULL;
}

static int keymap(int fd) {
    struct names {
        const char *rules, *model, *layout, *variant, *options;
    };
    void *lib = dlopen("libxkbcommon.so.0",RTLD_NOW|RTLD_LOCAL);
    if (!lib) return 0;
    void *(*context_new)(int) = dlsym(lib,"xkb_context_new");
    void (*context_unref)(void *) = dlsym(lib,"xkb_context_unref");
    void *(*map_new)(void *,const struct names *,int) = dlsym(lib,"xkb_keymap_new_from_names");
    char *(*serialize)(void *,int) = dlsym(lib,"xkb_keymap_get_as_string");
    void (*map_unref)(void *) = dlsym(lib,"xkb_keymap_unref");
    if (!context_new || !context_unref || !map_new || !serialize || !map_unref) return 0;
    struct names layout = {"evdev","pc105","us",NULL,NULL};
    void *context = context_new(0);
    void *map = context ? map_new(context,&layout,0) : NULL;
    char *text = map ? serialize(map,1) : NULL;
    if (map) map_unref(map);
    if (context) context_unref(context);
    dlclose(lib);
    if (!text) return 0;
    size_t len = strlen(text)+1;
    int seals = F_SEAL_SEAL|F_SEAL_GROW|F_SEAL_SHRINK|F_SEAL_WRITE;
    int ok = len <= 1<<20 && pwrite(fd,text,len,0) == (ssize_t)len && !fcntl(fd,F_ADD_SEALS,seals);
    free(text);
    return ok;
}

static void __attribute__((constructor)) start(void) {
    struct lx_library lib = {dlopen("libEGL-native.so",RTLD_NOW|RTLD_LOCAL),
                             dlopen("libGLESv2.so.2",RTLD_NOW|RTLD_LOCAL)};
    if (!lx_egl_open(lib,NULL,NULL)) lx_drop_connection();
    if (!getenv("LINXNU_DIRECT")) return;
    direct = 1;
    output = (struct lx_output){256,192,60000,NULL,allowed,present,stamp,key,NULL,
                                memfd_create("keymap",MFD_CLOEXEC|MFD_ALLOW_SEALING),lx_egl_targets(1),-1};
    if (output.keymap < 0) lx_drop_connection();
    const char *keyboard = getenv("LINXNU_INPUT");
    if (keyboard) {
        char *end;
        long n = strtol(keyboard,&end,10);
        if (*end || n < 3 || n > INT_MAX || !keymap(output.keymap)) lx_drop_connection();
        output.events = (int)n;
        if (getenv("LINXNU_PICK_WINDOW")) limit = 12;
    }
    if (pthread_create(&worker,NULL,serve,NULL)) lx_drop_connection();
}

__attribute__((visibility("default"))) __eglMustCastToProperFunctionPointerType eglGetProcAddress(const char *name) {
    return lx_egl_resolve(name);
}

static void __attribute__((destructor)) report(void) {
    if (direct) {
        shutdown(STDIN_FILENO,SHUT_RD);
        if (pthread_join(worker,NULL) || failed || frames != limit || close(output.keymap)) lx_drop_connection();
        if (output.events >= 0 && close(output.events)) lx_drop_connection();
    }
    if (!lx_egl_ok() || fd != -1) lx_drop_connection();
    fprintf(stderr,"Wayland EGL shutdown with %s\n",direct ? "direct buffers" : "wl_shm");
}
#endif
