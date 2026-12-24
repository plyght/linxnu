#include "host.h"

static char region[128] = "stream.test\0../escape\0/dev/null\0roundtrip";
static int permitted(word p, word n, int writable) {
    word start = (word)region + (writable ? 64 : 0);
    return n <= sizeof region - (writable ? 64 : 0) &&
           p - start <= sizeof region - (writable ? 64 : 0) - n;
}

static long request(word nr, word x, word y, word z) {
    word r[9] = {x, y, z, 0600, 0, 0, 0, 0, nr};
    return stream_call(r, permitted, 0);
}

int check_stream(void) {
    word path = (word)region;
    word src = path + 32, out = path + 64;
    if (request(56, -100, path + 12, 577) != -13 ||
        request(56, -100, path + 22, 577) != -13 ||
        request(56, -100, ~0ul, 577) != -14 ||
        request(56, -100, path, 194) != 3 ||
        request(25, 1, 1030, 10) != 10 ||
        request(24, 3, 1, 0) != 1 ||
        request(57, 3, 0, 0) ||
        request(64, 3, src, 9) != -9 ||
        request(64, 1, src, 9) != 9 ||
        request(62, 1, 0, 0) ||
        request(63, 1, path, 9) != -14 ||
        request(63, 1, out + 63, 9) != -14 ||
        request(63, 1, out, 9) != 9 ||
        request(24, 10, 1, 0) != 1 ||
        request(57, 10, 0, 0) ||
        request(35, -100, path, 0) ||
        request(56, -100, path, 0) != -2) return -1;
    for (unsigned i = 0; i < 9; ++i)
        if (region[64 + i] != region[32 + i]) return -1;
    puts_host("PASS Linux ramfs descriptor redirection, restore, readback and rejected paths\n");
    return 0;
}
