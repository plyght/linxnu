#include "runtime.h"
#include "../macos/port.h"
#include "../macos/address.h"
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

typedef unsigned long word;
enum { PAGE = 16384, STACK = 4 << 20 };
extern unsigned char ash_text[] __asm__("_ash_text");
extern unsigned char ash_text_end[] __asm__("_ash_text_end");
extern unsigned char ash_data[] __asm__("_ash_data");
extern unsigned char ash_data_end[] __asm__("_ash_data_end");
static unsigned char *stack;

static int inside(word p, word n, word base, word length) {
    return p >= base && n <= length && p - base <= length - n;
}

static long console(const word *r, int (*check)(word, word, int), long (*get)(unsigned char *),
                    void (*send)(int, const char *, int)) {
    (void)check;
    (void)get;
    (void)send;
    if (r[8] == 25 && r[0] <= 2 && r[1] == 1) return fcntl((int)r[0], F_GETFD);
    return -9;
}

static service_fn dispatch = console;
#include "../macos/distro.h"
#include "../loader/runtime.h"

static int valid(word p, word n, int write_access) {
    if (write_access && (distro_readonly(p, n) || glibc_readonly(p, n))) return 0;
    if (inside(p, n, (word)stack, STACK) ||
        inside(p, n, (word)ash_data, (word)ash_data_end - (word)ash_data)) return 1;
    if (!write_access && inside(p, n, (word)ash_text, (word)ash_text_end - (word)ash_text)) return 1;
    return memory_valid(p, n, write_access);
}

static long service(const word *r) {
    long rc;
    if (glibc_call(r, &rc)) return rc;
    switch (r[8]) {
    case 29: return -25;
    case 64:
        if (r[0] != 1 && r[0] != 2) return -9;
        if (r[2] > 65536 || !valid(r[1], r[2], 0)) return -14;
        return write((int)r[0], (void *)r[1], r[2]);
    case 214: case 215: case 216: case 222: case 226: case 233: return memory_call(r);
    default: return -38;
    }
}

int main(int argc, char **argv) {
    (void)distro_protect;
    int legacy = 0;
    if (argc > 1 && !strcmp(argv[1], "--legacy")) {
        legacy = 1;
        --argc;
        ++argv;
    }
    if (argc != 1 && (argc != 2 || (strcmp(argv[1], "group") && strcmp(argv[1], "timers")))) return 64;
    if (!glibc_init(argc, argv)) return 64;
    size_t length = STACK + 3 * PAGE;
    void *map = mmap(NULL, length, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (map == MAP_FAILED) return 125;
    stack = (void *)(((word)map + 2 * PAGE - 1) & ~(word)(PAGE - 1));
    if (mprotect(stack, STACK, PROT_READ | PROT_WRITE)) return 125;
    struct thread_stats s = {0};
    long rc = thread_run(glibc_stack(stack + STACK), valid, service, legacy, &s);
    fprintf(stderr, "status=%ld clone3=%lu clone=%lu waits=%lu wakes=%lu moves=%lu timeout=%lu eagain=%lu clears=%lu\n",
            rc, s.clone3s, s.clones, s.waits, s.wakes, s.moves, s.timeouts, s.races, s.cleared);
    memory_reset();
    munmap(map, length);
    return glibc_complete() ? (int)rc : 125;
}
