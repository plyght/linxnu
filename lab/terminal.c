#include "host.h"

enum { PAGE = 16384, SPACE = 32 << 20, HEAP_END = 16 << 20, UART = 0x9000000 };
extern unsigned char image_start[], image_end[];
int load_image(const unsigned char *, word, unsigned char *, unsigned char *, word *, word *, word *);
word make_stack(unsigned char *, word, word, word, const char *const *, word);

static word tables[2048] __attribute__((aligned(PAGE)));
static unsigned char pages[2048];
static word floor_addr, brk_addr;
static volatile unsigned *const uart = (void *)UART;

static void set_page(word i, unsigned flags) {
    word mode = (1ul << 53) | (3ul << 8) | (1ul << 10) | (1ul << 6) | 7;
    if (!(flags & 1)) mode |= 1ul << 54;
    if (!(flags & 2)) mode |= 1ul << 7;
    pages[i] = flags;
    tables[i] = flags ? (0x48000000ul + PAGE * i) | mode : 0;
}

static void sync_table(void) {
    __asm__ volatile("dsb ishst; tlbi vmalle1; dsb ish; isb" ::: "memory");
}

word terminal_prepare(word *root, word *stack) {
    unsigned char *memory = (void *)0x48000000ul;
    const char *const args[] = {"/bin/sh", "-s"};
    word entry, phdr;
    if (load_image(image_start, (word)image_end - (word)image_start, memory, pages,
                   &entry, &floor_addr, &phdr)) fail("invalid static ELF");
    brk_addr = floor_addr;
    *stack = make_stack(memory, entry, phdr, image_start[56], args, 2);
    if (!*stack) fail("initial stack");
    for (word i = 0; i < 2048; ++i)
        set_page(i, i >= 1984 ? 6 : pages[i]);
    root[0] = (word)tables | 3;
    uart[12] = 0x301;
    return entry;
}

static int valid(word p, word n, int writable) {
    if (p >= SPACE || n > SPACE - p) return 0;
    for (word i = p / PAGE; i * PAGE < p + n; ++i)
        if (!pages[i] || (writable && !(pages[i] & 2))) return 0;
    return 1;
}

static long change_brk(word next) {
    if (next < floor_addr || next > HEAP_END) return brk_addr;
    word from = (brk_addr + PAGE - 1) / PAGE;
    word to = (next + PAGE - 1) / PAGE;
    for (word i = from; i < to; ++i) set_page(i, 6);
    for (word i = to; i < from; ++i) set_page(i, 0);
    sync_table();
    for (word i = from * PAGE; i < to * PAGE; ++i) *(unsigned char *)i = 0;
    return brk_addr = next;
}

static long protect(word p, word n, word flags) {
    if (p % PAGE || flags != 1 || !valid(p, n, 1)) return -22;
    for (word i = p / PAGE; i * PAGE < p + n; ++i) set_page(i, 4);
    sync_table();
    return 0;
}

static long kernel(word nr, word x, word y, word z, word w) {
    long args[] = {x, y, z, w, 0, 0};
    return lkl_syscall(nr, args);
}

static long receive(unsigned char *dst) {
    while (uart[6] & 16) {}
    if (!dst) return 1;
    unsigned char c = uart[0];
    if (c == 4) return 0;
    *dst = c == 13 ? 10 : c;
    return 1;
}

static long service(word *r) {
    word x = r[0], y = r[1], z = r[2];
    switch (r[8]) {
    case 17: case 23: case 24: case 25: case 29: case 35: case 56: case 57:
    case 62: case 63: case 64: case 73: case 113: case 160:
        return stream_call(r, valid, receive);
    case 96: return kernel(172, 0, 0, 0, 0);
    case 172: case 173: case 174: case 175: case 176: case 177: case 178:
        return kernel(r[8], 0, 0, 0, 0);
    case 214: return change_brk(x);
    case 226: return protect(x, y, z);
    default: return -38;
    }
}

void trap(word *r, word esr) {
    if ((esr >> 26) != 0x15 || (esr & 0xffff)) fail("invalid syscall");
    if (r[8] == 93 || r[8] == 94) {
        puts_host("\nexit status ");
        hex(r[0]);
        puts_host("\n");
        linux_stop();
        puts_host("HALTED\n");
        for (;;) __asm__ volatile("wfe");
    }
    r[0] = service(r);
}
