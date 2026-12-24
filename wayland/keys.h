#pragma once
#include <stdint.h>
#include "slots.h"

enum { LX_ESCAPE = 1, LX_F11 = 87, LX_CHECK_FRAMES = 7 };

static inline uint32_t lx_check_key(unsigned frames) {
    if (frames == 3 || frames == 5) return LX_F11;
    if (frames+1 == LX_CHECK_FRAMES) return LX_ESCAPE;
    return 0;
}

enum { LX_RESIZE_FRAMES = 24 };

static inline int lx_resize_step(struct lx_exchange *exchange, unsigned frame) {
    static const uint32_t sizes[][2] = {{128,96},{511,287},{96,160},{256,192}};
    if (frame%5 == 4 && frame < LX_RESIZE_FRAMES) {
        unsigned i = frame/5;
        if (!lx_request_size(exchange,sizes[i][0],sizes[i][1])) return -1;
    }
    return frame == LX_RESIZE_FRAMES;
}
