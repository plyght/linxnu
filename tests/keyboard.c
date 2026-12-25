#include "../macos/keyboard.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

struct events {
    int count, fail, data[512];
};

static int emit(void *context, uint16_t code, int32_t value) {
    struct events *events = context;
    assert(code > 0 && code < 256 && (value == 0 || value == 1));
    if (events->fail && !--events->fail) return 0;
    assert(events->count < 512);
    events->data[events->count++] = value ? code : -code;
    return 1;
}

#define EXPECT(...) do { \
    const int expected[] = {__VA_ARGS__}; \
    assert((size_t)events.count == sizeof expected / sizeof *expected); \
    assert(!memcmp(events.data, expected, sizeof expected)); \
    events.count = 0; \
} while (0)

static void pair(unsigned left, unsigned right, int l, int r,
                 unsigned aggregate, unsigned side_l, unsigned side_r) {
    struct events events = {0};
    struct lx_keyboard k = {emit, &events, {0}, 0};
    assert(lx_keyboard_flags(&k, left, aggregate | side_l));
    assert(lx_keyboard_flags(&k, right, aggregate | side_l | side_r));
    assert(lx_keyboard_flags(&k, UINT16_MAX, aggregate | side_l | side_r));
    assert(lx_keyboard_flags(&k, left, aggregate | side_r));
    assert(lx_keyboard_flags(&k, UINT16_MAX, aggregate | side_r));
    assert(lx_keyboard_flags(&k, right, 0));
    EXPECT(l, r, -l, -r);
    assert(lx_keyboard_flags(&k, right, aggregate | side_r));
    assert(lx_keyboard_flags(&k, left, aggregate | side_l | side_r));
    assert(lx_keyboard_flags(&k, right, aggregate | side_l));
    assert(lx_keyboard_release(&k));
    assert(lx_keyboard_release(&k));
    EXPECT(r, l, -r, -l);
}

int main(void) {
    struct events events = {0};
    struct lx_keyboard k = {emit, &events, {0}, 0};
    for (int sides = 0; sides <= 1; ++sides) {
        pair(56, 60, 42, 54, 1u << 17, 2*sides, 4*sides);
        pair(59, 62, 29, 97, 1u << 18, sides, 0x2000*sides);
        pair(58, 61, 56, 100, 1u << 19, 0x20*sides, 0x40*sides);
        pair(55, 54, 125, 126, 1u << 20, 8*sides, 0x10*sides);
    }
    assert(lx_keyboard_flags(&k, 59, 0x40001));
    assert(lx_keyboard_key(&k, 103, 1));
    assert(lx_keyboard_key(&k, 103, 1));
    assert(lx_keyboard_key(&k, 103, 2));
    assert(lx_keyboard_key(&k, UINT16_MAX, 1));
    assert(lx_keyboard_key(&k, 63, 1));
    assert(lx_keyboard_release(&k));
    assert(lx_keyboard_key(&k, 103, 0));
    EXPECT(29, 87, -87, -29);

    assert(lx_keyboard_flags(&k, UINT16_MAX, 0x10000));
    assert(lx_keyboard_flags(&k, 57, 0x10000));
    assert(lx_keyboard_release(&k));
    assert(lx_keyboard_flags(&k, UINT16_MAX, 0x10000));
    assert(lx_keyboard_flags(&k, 57, 0));
    EXPECT(58, -58, 58, -58);
    events.fail = 2;
    assert(!lx_keyboard_flags(&k, 57, 0x10000));
    assert(lx_keyboard_flags(&k, UINT16_MAX, 0x10000));
    EXPECT(58, -58);
    events.fail = 1;
    assert(!lx_keyboard_flags(&k, 57, 0));
    assert(lx_keyboard_flags(&k, UINT16_MAX, 0));
    EXPECT(58, -58);

    assert(lx_keyboard_flags(&k, UINT16_MAX, 0x1e2034));
    assert(lx_keyboard_key(&k, 0, 1));
    events.fail = 1;
    assert(!lx_keyboard_release(&k));
    assert(lx_keyboard_release(&k));
    EXPECT(54, 97, 56, 126, 30, -126, -56, -54, -97, -30);

    for (unsigned i = 0; i < 128; ++i) assert(lx_keyboard_key(&k, i, 1));
    unsigned char seen[256] = {0};
    int count = events.count;
    for (int i = 0; i < count; ++i) {
        int key = events.data[i];
        assert(key > 0 && !seen[key]);
        seen[key] = 1;
    }
    for (int i = 1; i <= 69; ++i) assert(seen[i] == (i != 58));
    for (int i = 102; i <= 111; ++i) assert(seen[i]);
    for (int i = 183; i <= 190; ++i) assert(seen[i]);
    assert(lx_keyboard_release(&k) && events.count == 2*count);
    for (int i = count; i < events.count; ++i) {
        int key = -events.data[i];
        assert(key > 0 && seen[key]);
        seen[key] = 0;
    }
    for (int i = 0; i < 256; ++i) assert(!seen[i]);
    printf("PASS %d Mac keys, paired modifiers, Caps Lock and focus loss with delivery retries\n", count + 1);
    return 0;
}
