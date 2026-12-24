#define _GNU_SOURCE
#include "server.h"
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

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

static int present(void *context, const struct lx_frame *frame) {
    unsigned *count = context;
    uint32_t header[] = {frame->width,frame->height,frame->format,frame->scale};
    size_t pixels = (size_t)frame->width*frame->height;
    if (fwrite(header,sizeof header,1,stdout) != 1 || fwrite(frame->pixels,4,pixels,stdout) != pixels ||
        fflush(stdout)) return -1;
    return ++*count == 3;
}

static uint32_t timestamp(void *context) {
    unsigned *count = context;
    return *count*1000/60;
}

int main(void) {
    unsigned frames = 0;
#ifdef HOSTED_WAYLAND
    const struct lx_output output = {800,600,60000,&frames,NULL,present,timestamp};
    return lx_run(&output) ? 1 : 0;
#else
    const struct lx_output output = {800,600,60000,&frames,allowed,present,timestamp};
    return lx_serve(STDIN_FILENO,&output) ? 1 : 0;
#endif
}
