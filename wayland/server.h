#pragma once
#include <stdint.h>

struct lx_frame {
    const uint32_t *pixels;
    uint32_t width, height, format, scale, image;
};

struct lx_key_event {
    int64_t seconds, microseconds;
    uint16_t type, code;
    int32_t value;
};

struct lx_output {
    uint32_t width, height, millihertz;
    void *context;
    int (*allowed)(void *, int);
    int (*present)(void *, const struct lx_frame *);
    uint32_t (*timestamp)(void *);
    uint32_t (*key)(void *);
    void (*fullscreen)(void *, int);
    int keymap;
    struct lx_exchange *targets;
    int events;
};

int lx_serve(int, const struct lx_output *);
int lx_unnamed_socket(int, int);
int lx_run(const struct lx_output *, const char *);
