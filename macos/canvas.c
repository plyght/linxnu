#include "canvas.h"
#include "port.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

typedef unsigned long word;
enum { STACK = 1 << 20, FD = 63 };
static const struct canvas_target *target;
static service_fn service;
static unsigned char *stack;
static int mapped;
extern long enter_ash(word *) __asm__("_enter_ash");
long canvas_syscall(const word *) __asm__("_ash_syscall");

static int valid(word p, word n, int write_access) {
    (void)write_access;
    return p >= (word)stack && n <= STACK && p-(word)stack <= STACK-n;
}

long canvas_syscall(const word *r) {
    word request = r[8], size = (word)target->stride * target->height;
    if (request == 222) {
        if (mapped || r[0] || r[1] != size || r[2] != 3 || r[3] != 1 || r[4] != FD || r[5])
            return -22;
        mapped = 1;
        return (long)target->pixels;
    }
    if (request == 215) {
        if (!mapped || r[0] != (word)target->pixels || r[1] != size) return -22;
        mapped = 0;
        return 0;
    }
    if (!mapped) return -9;
    if (request == 63 && r[0] == 0) {
        if (r[2] != sizeof(struct canvas_event) || !valid(r[1], r[2], 1)) return -14;
        int result = target->receive(target->owner, (struct canvas_event *)r[1]);
        return result > 0 ? (long)sizeof(struct canvas_event) : result;
    }
    if (request == 64 && r[0] == 1) {
        word count;
        if (r[2] != sizeof count || !valid(r[1], r[2], 0)) return -14;
        memcpy(&count, (const void *)r[1], sizeof count);
        if (count != 1) return -22;
        return target->publish(target->owner) ? (long)sizeof count : -5;
    }
    if (request == 35 || request == 56 ||
        (r[0] >= 3 && (request == 57 || request == 62 || request == 63 || request == 64)))
        return service(r, valid, NULL, NULL);
    return -38;
}

static int render(linux_uname_fn identity, service_fn dispatch, syscall_fn linux_call) {
    (void)linux_call;
    (void)identity;
    service = dispatch;
    word *sp = (word *)(stack+STACK-256);
    char *args = (char *)(sp+8);
    sp[0] = 5;
    sp[1] = (word)args;
    memcpy(args, "canvas", 7);
    unsigned values[] = {target->width, target->height, target->stride, FD};
    for (int i = 0; i < 4; ++i) {
        args += 16;
        if (snprintf(args, 16, "%u", values[i]) <= 0) return 1;
        sp[i+2] = (word)args;
    }
    sp[6] = sp[7] = 0;
    long status = enter_ash(sp);
    if (status || mapped) fprintf(stderr, "Framebuffer client failed (%ld, mapped=%d)\n", status, mapped);
    return status != 0 || mapped;
}

static void log_line(const char *s, int n) {
    if (n > 0) fwrite(s, 1, (size_t)n, stderr);
}

static unsigned long long clock_ns(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return 1000000000ull*t.tv_sec + t.tv_nsec;
}

int canvas_run(const struct canvas_target *frame) {
    if (target || !frame || !frame->receive || !frame->publish || !frame->pixels ||
        frame->width < 320 || frame->width > CANVAS_MAX_EDGE ||
        frame->height < 200 || frame->height > CANVAS_MAX_EDGE ||
        frame->stride < 4*frame->width || frame->stride > 4*CANVAS_MAX_EDGE ||
        (frame->stride | (word)frame->pixels) % 4 ||
        frame->length < (word)frame->stride * frame->height) return 1;
    word n = 96ul << 20;
    void *arena = calloc(1, n);
    stack = malloc(STACK);
    target = frame;
    long switches = stack && arena ? linxnu_run(arena, n, log_line, clock_ns, render) : -1;
    free(stack);
    free(arena);
    return switches <= 0;
}
