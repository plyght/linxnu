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

struct lx_exchange {
    struct lx_target *slots;
    atomic_uint_fast64_t extent;
    _Atomic(uint32_t) *millihertz;
};

static inline int lx_request_size(struct lx_exchange *exchange, uint32_t width, uint32_t height) {
    if (!exchange || !width || width > 8192 || !height || height > 8192 ||
        width*height > (128u<<20)/4) return 0;
    atomic_store(&exchange->extent,((uint64_t)width<<32)|height);
    return 1;
}

static inline int lx_move(struct lx_target *target, int from, int to) {
    return atomic_compare_exchange_strong(&target->stage,&from,to);
}
