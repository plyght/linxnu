#include "bind.h"
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

void *lx_imports[64] __asm__("_lx_imports");
extern const uint32_t lx_count __asm__("_lx_count");
extern const char lx_names[] __asm__("_lx_names");

int lx_bind(struct lx_library lib, void *display, void *surface) {
    if (!lib.egl || !lib.gles || !lx_count || lx_count > 64) return 0;
    const char *name = lx_names;
    for (uint32_t i = 0; i < lx_count; ++i) {
        void *entry = dlsym(name[0] == 'e' ? lib.egl : lib.gles,name);
        if (!entry) { fprintf(stderr,"Missing %s\n",name); return 0; }
        if (display && !strcmp(name,"eglGetDisplay")) entry = display;
        if (surface && !strcmp(name,"eglCreatePbufferSurface")) entry = surface;
        lx_imports[i] = entry;
        name += strlen(name)+1;
    }
    return 1;
}

#ifndef __APPLE__
#include "draw.h"
extern int rebound_draw(unsigned char *, char *) __asm__("_linux_draw");

int linux_draw(unsigned char *pixels, char *renderer) {
    struct lx_library lib = {dlopen("libEGL.so.1",RTLD_NOW|RTLD_LOCAL),
                             dlopen("libGLESv2.so.2",RTLD_NOW|RTLD_LOCAL)};
    if (!lx_bind(lib,NULL,NULL)) return 20;
    return rebound_draw(pixels,renderer);
}
#endif
