#define _GNU_SOURCE
#include "server.h"
#include "keys.h"
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#ifdef WAYLAND_EGL
#include "egl.h"
#include <dlfcn.h>
#endif

#ifndef HOSTED_WAYLAND
static int allowed(void *context, int fd) {
    (void)context;
#ifdef __linux__
    char path[64], link[256];
    int n = snprintf(path,sizeof path,"/proc/self/fd/%d",fd);
    if (n < 0 || n >= (int)sizeof path || fcntl(fd,F_GET_SEALS) < 0) return 0;
    return readlink(path,link,sizeof link) >= 7 && !memcmp(link,"/memfd:",7);
#else
    (void)fd;
    return 0;
#endif
}

#endif

struct state {
    unsigned frames, toggles;
    int keyboard, queue, resizing;
    struct lx_exchange *exchange;
};

static int present(void *context, const struct lx_frame *frame) {
    struct state *state = context;
    if (state->keyboard && state->frames >= LX_CHECK_FRAMES) return -1;
    uint32_t header[] = {frame->width,frame->height,frame->format,frame->scale};
    size_t pixels = (size_t)frame->width*frame->height;
    const uint32_t *data = frame->pixels;
#ifdef WAYLAND_EGL
    if (frame->image) data = lx_egl_capture(frame->image);
#endif
    if (!data || fwrite(header,sizeof header,1,stdout) != 1 || fwrite(data,4,pixels,stdout) != pixels ||
        fflush(stdout)) return -1;
    ++state->frames;
    if (state->resizing) return lx_resize_step(state->exchange,state->frames);
    return !state->keyboard && state->frames == (state->queue ? 60u : 3u);
}

static uint32_t timestamp(void *context) {
    struct state *state = context;
    return state->frames*1000/60;
}

static uint32_t key(void *context) {
    struct state *state = context;
    return state->keyboard ? lx_check_key(state->frames) : 0;
}

static void fullscreen(void *context, int enabled) {
    struct state *state = context;
    if ((!state->toggles) != enabled) state->toggles = 99;
    ++state->toggles;
}

int main(int argc, char **argv) {
    struct state state = {0};
    struct lx_output output = {800,600,60000,&state,NULL,present,timestamp,NULL,NULL,-1,NULL,-1};
#ifdef WAYLAND_EGL
    if (argc != 2) return 2;
    int direct = !strcmp(argv[1],"--direct-check") || !strcmp(argv[1],"--direct-triangle-check");
    state.resizing = !strcmp(argv[1],"--resize-check");
    state.queue = state.resizing || !strcmp(argv[1],"--queue-check");
    if (!direct && !state.queue && strcmp(argv[1],"--check") && strcmp(argv[1],"--triangle-check")) return 2;
    struct lx_library lib = {dlopen("libEGL.so.1",RTLD_NOW|RTLD_LOCAL),
                             dlopen("libGLESv2.so.2",RTLD_NOW|RTLD_LOCAL)};
    if (!lx_egl_init(lib,NULL,NULL)) return 1;
    state.keyboard = !state.queue;
    if (direct || state.queue) state.exchange = output.targets = lx_egl_targets(state.queue);
#else
    struct lx_exchange geometry = {0};
    if (argc == 2 && !strcmp(argv[1],"--keyboard")) state.keyboard = 1;
    else if (argc == 2 && !strcmp(argv[1],"--panel-reference")) state.queue = 1;
    else if (argc == 2 && !strcmp(argv[1],"--resize-reference")) {
        state.resizing = 1;
        state.exchange = output.targets = &geometry;
    } else if (argc != 1 && (argc != 2 || strcmp(argv[1],"--reference"))) return 2;
#endif
    if (argc == 2) {
        output.width = 256;
        output.height = 192;
        output.key = key;
        output.fullscreen = fullscreen;
    }
#ifdef HOSTED_WAYLAND
    int result = lx_run(&output,argc == 2 && !strstr(argv[1],"triangle") ? "-v" : NULL);
#ifdef WAYLAND_EGL
    if (!lx_egl_ok()) return 1;
#endif
#else
    output.allowed = allowed;
#ifdef __linux__
    if (output.key) {
        output.keymap = memfd_create("linxnu-keymap",MFD_CLOEXEC);
        if (output.keymap < 0) return 1;
    }
#endif
    int result = lx_serve(STDIN_FILENO,&output);
    if (output.keymap >= 0) close(output.keymap);
#endif
    if (result || (state.keyboard && (state.frames != LX_CHECK_FRAMES || state.toggles != 2))) return 1;
    return 0;
}
