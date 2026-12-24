#pragma once
#include <stdatomic.h>
#include <stdint.h>

#define LX_FACTORY "linxnu_buffer_manager_v1"
enum { LX_SLOTS = 2 };
enum lx_stage {
    LX_EMPTY, LX_OFFERED, LX_RENDER, LX_SUBMITTED, LX_READING, LX_RELEASED, LX_RETIRED
};

struct lx_target {
    atomic_int stage;
    uint32_t token, width, height;
};

static inline int lx_move(struct lx_target *target, int from, int to) {
    return atomic_compare_exchange_strong(&target->stage,&from,to);
}
