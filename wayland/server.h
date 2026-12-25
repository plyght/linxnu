#pragma once
#include <stdint.h>

struct lx_frame {
    const uint32_t *pixels;
    uint32_t width, height, format, scale, image;
};

enum {
    LX_KEY = 1, LX_AXIS = 2, LX_ABSOLUTE = 3, LX_CLOSE = 4, LX_RESIZE = 5,
    LX_HORIZONTAL = 6, LX_VERTICAL = 8, LX_POINTER_LEAVE = UINT16_MAX,
    LX_BTN_LEFT = 272, LX_BTN_RIGHT = 273, LX_BTN_MIDDLE = 274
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
