#include "keyboard.h"

enum { COMMAND_R = 54, COMMAND_L, SHIFT_L, CAPS, OPTION_L, CONTROL_L, SHIFT_R, OPTION_R, CONTROL_R };

static const uint8_t evdev[128] = {
    [0x00] = 30, 31, 32, 33, 35, 34, 44, 45, 46, 47, 86, 48, 16, 17, 18, 19,
    [0x10] = 21, 20, 2, 3, 4, 5, 7, 6, 13, 10, 8, 12, 9, 11, 27, 24,
    [0x20] = 22, 26, 23, 25, 28, 38, 36, 40, 37, 39, 43, 51, 53, 49, 50, 52,
    [0x30] = 15, 57, 41, 14, 0, 1,
    [COMMAND_R] = 126, [COMMAND_L] = 125, [SHIFT_L] = 42, [CAPS] = 58,
    [OPTION_L] = 56, [CONTROL_L] = 29, [SHIFT_R] = 54, [OPTION_R] = 100, [CONTROL_R] = 97,
    [0x40] = 187, 83, 0, 55, 0, 78, 0, 69, 115, 114, 113, 98, 96, 0, 74, 188,
    [0x50] = 189, 117, 82, 79, 80, 81, 75, 76, 77, 71, 190, 72, 73, 124, 89, 95,
    [0x60] = 63, 64, 65, 61, 66, 67, 0, 87, 0, 183, 186, 184, 0, 68, 0, 88,
    [0x70] = 0, 185, 110, 102, 104, 111, 62, 107, 60, 109, 59, 105, 106, 108, 103
};

static int send_key(struct lx_keyboard *k, uint16_t key, int pressed) {
    if (k->down[key] == pressed) return 1;
    if (!k->emit(k->context, evdev[key], pressed)) return 0;
    k->down[key] = (uint8_t)pressed;
    return 1;
}

int lx_keyboard_key(struct lx_keyboard *k, uint16_t key, int pressed) {
    if (key >= sizeof evdev || !evdev[key] || key == CAPS || (pressed != 0 && pressed != 1)) return 1;
    return send_key(k, key, pressed);
}

static int modifier(struct lx_keyboard *k, uint16_t changed, uint64_t flags, unsigned aggregate,
                    unsigned left, unsigned right, unsigned left_mask, unsigned right_mask) {
    int l = !!(flags & left_mask), r = !!(flags & right_mask);
    if (!l && !r && (flags & aggregate)) {
        l = k->down[left];
        r = k->down[right];
        if (changed == left) l = !l || !r;
        if (changed == right) r = !r || !l;
        if (!l && !r) l = 1;
    }
    if (l && !send_key(k, left, 1)) return 0;
    if (r && !send_key(k, right, 1)) return 0;
    return (l || send_key(k, left, 0)) && (r || send_key(k, right, 0));
}

int lx_keyboard_flags(struct lx_keyboard *k, uint16_t changed, uint64_t flags) {
    if (!send_key(k, CAPS, 0)) return 0;
    int caps = !!(flags & (1u << 16));
    if (caps != k->caps) {
        if (!send_key(k, CAPS, 1)) return 0;
        k->caps = (uint8_t)caps;
        if (!send_key(k, CAPS, 0)) return 0;
    }
    return modifier(k, changed, flags, 1u << 17, SHIFT_L, SHIFT_R, 2, 4) &&
           modifier(k, changed, flags, 1u << 18, CONTROL_L, CONTROL_R, 1, 0x2000) &&
           modifier(k, changed, flags, 1u << 19, OPTION_L, OPTION_R, 0x20, 0x40) &&
           modifier(k, changed, flags, 1u << 20, COMMAND_L, COMMAND_R, 8, 0x10);
}

int lx_keyboard_release(struct lx_keyboard *k) {
    int ok = 1;
    for (unsigned i = 0; i < sizeof evdev; ++i)
        if (i < COMMAND_R || i > CONTROL_R) ok &= send_key(k, i, 0);
    for (unsigned i = COMMAND_R; i <= CONTROL_R; ++i) ok &= send_key(k, i, 0);
    return ok;
}
