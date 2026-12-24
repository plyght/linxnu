#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "host.h"

int load_image(const unsigned char *, word, unsigned char *, unsigned char *, word *, word *, word *);
word make_stack(unsigned char *, word, word, word, const char *const [], word);

static unsigned char memory[0x2000000], pages[2048];
static unsigned char image[0x200000];
static word pc, end, table;

static void put(word offset, word value, word width) {
    for (word i = 0; i < width; ++i) image[offset + i] = (unsigned char)(value >> (i * 8));
}

static word at(word sp, word index) {
    word value;
    memcpy(&value, memory + sp + index * 8, sizeof value);
    return value;
}

static int load(word n) {
    return load_image(image, n, memory, pages, &pc, &end, &table);
}

static void reject(word offset, word value, word width) {
    unsigned char old[8];
    memcpy(old, image + offset, width);
    put(offset, value, width);
    assert(load(272) < 0);
    memcpy(image + offset, old, width);
    assert(pc == 0 && end == 0 && table == 0 && pages[256] == 0 && memory[0x400000] == 67);
}

static void synthetic(void) {
    memcpy(image, "\177ELF\2\1\1", 7);
    put(16, 2, 2);
    put(18, 183, 2);
    put(20, 1, 4);
    put(24, 0x4000f0, 8);
    put(32, 64, 8);
    put(52, 64, 2);
    put(54, 56, 2);
    put(56, 3, 2);
    put(64, 1, 4);
    put(68, 5, 4);
    put(80, 0x400000, 8);
    put(96, 256, 8);
    put(104, 256, 8);
    put(112, 16384, 8);
    put(120, 1, 4);
    put(124, 6, 4);
    put(128, 264, 8);
    put(136, 0x404108, 8);
    put(152, 8, 8);
    put(160, 16384, 8);
    put(168, 16384, 8);
    put(176, 7, 4);
    put(180, 4, 4);
    put(184, 264, 8);
    put(192, 0x404108, 8);
    put(208, 8, 8);
    put(216, 32, 8);
    put(224, 8, 8);
    put(264, 45, 1);
    memset(memory + 0x400000, 67, 0x10000);
    for (word n = 0; n < 272; ++n) assert(load(n) < 0);
    reject(0, 0, 1);
    reject(4, 1, 1);
    reject(5, 2, 1);
    reject(16, 3, 2);
    reject(18, 62, 2);
    reject(24, 0x4000f2, 8);
    reject(24, 0x400100, 8);
    reject(24, 0x404108, 8);
    reject(32, ~0ul, 8);
    reject(56, 65535, 2);
    reject(68, 7, 4);
    reject(80, 0x3fc000, 8);
    reject(96, 257, 8);
    reject(112, 65535, 8);
    reject(128, ~0ul, 8);
    reject(136, 0x400108, 8);
    reject(136, 0x7fc108, 8);
    reject(136, 0x404109, 8);
    reject(160, ~0ul, 8);
    reject(176, 2, 4);
    reject(176, 3, 4);
    reject(180, 7, 4);
    reject(192, 0x404110, 8);
    reject(216, 0x10000, 8);
    reject(224, 3, 8);
    assert(load(272) == 0 && pc == 0x4000f0 && end == 0x40c000 && table == 0x400040);
    assert(!memcmp(memory + 0x400000, image, 256));
    assert(pages[256] == 5 && pages[257] == 6 && pages[258] == 6 && !pages[259]);
    assert(memory[0x404108] == 45 && memory[end] == 67);
    for (word i = 0x400100; i < end; ++i)
        if (i != 0x404108) assert(memory[i] == 0);
}

static void stack(void) {
    const char *argv[] = {"busybox", "sh", "-c", "echo linux"};
    word sp = make_stack(memory, pc, table, 3, argv, 4);
    assert(sp >= 0x1ff0000 && sp < sizeof memory && !(sp & 15));
    assert(at(sp, 0) == 4 && !at(sp, 5) && !at(sp, 8));
    for (word i = 0; i < 4; ++i)
        assert(!strcmp((const char *)memory + at(sp, 1 + i), argv[i]));
    assert(!strcmp((const char *)memory + at(sp, 6), "PATH=/bin:/usr/bin"));
    word aux[32] = {0};
    for (word i = 9; at(sp, i); i += 2) {
        assert(i < 50 && at(sp, i) < 32);
        aux[at(sp, i)] = at(sp, i + 1);
    }
    assert(aux[3] == table && aux[4] == 56 && aux[5] == 3 && aux[6] == 16384);
    assert(aux[9] == pc && aux[16] == 3 && !aux[23] && aux[31] == at(sp, 1));
    assert(aux[25] > sp && aux[25] <= sizeof memory - 16);
    assert(!make_stack(memory, pc, table, 3, argv, 0));
    assert(!make_stack(memory, pc, table, 3, argv, 65));
    assert(!make_stack(memory, pc, table, 65, argv, 4));
    assert(!make_stack(memory, pc, table, 3, 0, 1));
    static char large[65538];
    memset(large, 'X', sizeof large - 1);
    argv[0] = large;
    memory[0x1feffff] = 129;
    assert(!make_stack(memory, pc, table, 3, argv, 4) && memory[0x1feffff] == 129);
    argv[0] = 0;
    assert(!make_stack(memory, pc, table, 3, argv, 4));
}

int main(int argc, char **argv) {
    synthetic();
    stack();
    if (argc == 2) {
        FILE *f = fopen(argv[1], "rb");
        assert(f);
        word bytes = fread(image, 1, sizeof image, f);
        assert(feof(f) && !ferror(f));
        fclose(f);
        memset(pages, 0, sizeof pages);
        assert(!load(bytes) && pc == 0x400680 && table == 0x400040 && end == 0x5ec000);
        assert(!memcmp(memory + 0x400000, image, 0x1cb1ac));
        assert(!memcmp(memory + 0x5d8a90, image + 0x1d8a90, 0x9201));
        puts("PASS BusyBox load segments match packaged ELF bytes");
    }
    puts("PASS static ARM64 image bounds, load permissions, TLS and initial stack");
}
