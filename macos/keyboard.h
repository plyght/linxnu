#pragma once
#include <stdint.h>

struct lx_keyboard {
    int (*emit)(void *, uint16_t, int32_t);
    void *context;
    uint8_t down[128], caps;
};

int lx_keyboard_key(struct lx_keyboard *, uint16_t, int);
int lx_keyboard_flags(struct lx_keyboard *, uint16_t, uint64_t);
int lx_keyboard_release(struct lx_keyboard *);
