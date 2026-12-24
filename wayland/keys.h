#pragma once
#include <stdint.h>

enum { LX_ESCAPE = 1, LX_F11 = 87, LX_CHECK_FRAMES = 7 };

static inline uint32_t lx_check_key(unsigned frames) {
    if (frames == 3 || frames == 5) return LX_F11;
    if (frames == LX_CHECK_FRAMES) return LX_ESCAPE;
    return 0;
}
