#include "../macos/address.h"
#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

typedef unsigned long word;
enum { P = 16384, M = 1 << 20 };

#define CHECK(condition) do { \
    if (!(condition)) { \
        fprintf(stderr, "%s:%d failed %s\n", __FILE__, __LINE__, #condition); \
        exit(1); \
    } \
} while (0)

static long call(word nr, word a, word b, word c, word d, word e, word f) {
    const word r[9] = {a, b, c, d, e, f, 0, 0, nr};
    return memory_call(r);
}

static word mapping(word bytes, word mode) {
    long p = call(222, 0, bytes, mode, 0x22, ~0ul, 0);
    CHECK(p > 0 && p % P == 0);
    return (word)p;
}

static long protect(word p, word n, word mode) {
    return call(226, p, n, mode, 0, 0, 0);
}

static long unmap(word p, word n) {
    return call(215, p, n, 0, 0, 0, 0);
}

static long discard(word p, word n) {
    return call(233, p, n, 4, 0, 0, 0);
}

static long resize(word p, word old, word n, word flags) {
    return call(216, p, old, n, flags, 0, 0);
}

static word set_break(word p) {
    return (word)call(214, p, 0, 0, 0, 0, 0);
}

static void readonly(word p) {
    int fd[2];
    CHECK(pipe(fd) == 0);
    CHECK(write(fd[1], "X", 1) == 1);
    errno = 0;
    CHECK(read(fd[0], (void *)p, 1) == -1 && errno == EFAULT);
    CHECK(close(fd[0]) == 0 && close(fd[1]) == 0);
}

static void inaccessible(word p) {
    int fd[2];
    CHECK(pipe(fd) == 0);
    errno = 0;
    CHECK(write(fd[1], (const void *)p, 1) == -1 && errno == EFAULT);
    CHECK(close(fd[0]) == 0 && close(fd[1]) == 0);
}

static void boundaries(void) {
    CHECK(memory_call(NULL) == -14);
    CHECK(call(999, 0, 0, 0, 0, 0, 0) == -38);
    CHECK(call(222, 0, 0, 3, 0x22, ~0ul, 0) < 0);
    CHECK(call(222, 0, ULONG_MAX, 3, 0x22, ~0ul, 0) < 0);
    CHECK(call(222, 0, P, 3, 0x22, 0, 0) < 0);
    CHECK(call(222, 0, P, 3, 0x22, ~0ul, P) < 0);
    CHECK(call(222, 0, P, 3, 0x21, ~0ul, 0) < 0);
    CHECK(call(222, 0, P, 5, 0x22, ~0ul, 0) == -13);
    CHECK(call(222, 0, P, 7, 0x22, ~0ul, 0) == -13);
    CHECK(!memory_valid(0, 1, 1));
    CHECK(!memory_valid(ULONG_MAX - 3, 8, 0));
    CHECK(protect(ULONG_MAX - P + 1, P, 3) < 0);
    CHECK(unmap(ULONG_MAX - P + 1, 2 * P) < 0);

    void *host = mmap(NULL, P * 3, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    CHECK(host != MAP_FAILED);
    word h = ((word)host + P - 1) & ~(word)(P - 1);
    *(unsigned char *)h = 42;
    CHECK(!memory_valid(h, 1, 1));
    CHECK(discard(h, P) == -12);
    CHECK(protect(h, P, 0) < 0 && unmap(h, P) < 0 && resize(h, P, 2 * P, 1) < 0);
    CHECK(call(222, h, P, 3, 0x32, ~0ul, 0) < 0);
    CHECK(call(222, h, P, 3, 0x100022, ~0ul, 0) < 0);
    long other = call(222, h, P, 3, 0x24022, 0xfffffffful, 0);
    CHECK(other > 0 && (word)other != h);
    CHECK(call(216, (word)other, P, 2 * P, 3, h, 0) < 0);
    memory_reset();
    CHECK(*(unsigned char *)h == 42);
    CHECK(munmap(host, P * 3) == 0);
}

static void protections(void) {
    word p = mapping(5 * P - 3, 3);
    CHECK(!memory_valid(p, 0, 1));
    CHECK(!memory_valid(p - 1, 2, 0));
    CHECK(!memory_valid(p + 5 * P, 1, 0));
    CHECK(memory_valid(p, 5 * P, 1));
    CHECK(!memory_valid(p, 5 * P + 1, 1));
    inaccessible(p - 1);
    inaccessible(p + 5 * P);
    memset((void *)p, 23, 5 * P);
    CHECK(protect(p + 1, P, 1) < 0 && unmap(p, 0) < 0);
    CHECK(protect(p, P, 4) == -13 && protect(p, P, 7) == -13);
    CHECK(protect(p + P, P + 1, 1) == 0);
    CHECK(memory_valid(p, 5 * P, 0));
    CHECK(!memory_valid(p + P - 1, 2, 1));
    CHECK(!memory_valid(p + 3 * P - 1, 2, 1));
    readonly(p + P);
    CHECK(protect(p + 2 * P, 1, 0) == 0);
    CHECK(!memory_valid(p, 5 * P, 0));
    CHECK(memory_valid(p, 2 * P, 0));
    inaccessible(p + 2 * P);
    CHECK(protect(p + P, 3 * P, 3) == 0);
    CHECK(memory_valid(p, 5 * P, 1));
    CHECK(*(unsigned char *)(p + 2 * P) == 23);
    CHECK(unmap(p + P, P + 1) == 0);
    CHECK(!memory_valid(p + P, 1, 0));
    CHECK(!memory_valid(p, 5 * P, 0));
    CHECK(memory_valid(p, P, 1) && memory_valid(p + 3 * P, 2 * P, 1));
    inaccessible(p + P);
    CHECK(unmap(p, 5 * P) < 0 && protect(p, 5 * P, 0) < 0);
    CHECK(*(unsigned char *)p == 23 && *(unsigned char *)(p + 3 * P) == 23);
    CHECK(unmap(p, 1) == 0 && unmap(p, P) < 0);
    CHECK(unmap(p + 3 * P, P) == 0 && memory_valid(p + 4 * P, P, 1));
    memory_reset();
    CHECK(!memory_valid(p + 4 * P, 1, 0));
}

static void heap_test(void) {
    word base = set_break(0);
    CHECK(base && base % P == 0 && !memory_valid(base, 1, 0));
    CHECK(set_break(base - 1) == base && set_break(ULONG_MAX) == base);
    CHECK(set_break(base + 3 * P + 7) == base + 3 * P + 7);
    CHECK(memory_valid(base, 3 * P + 7, 1));
    CHECK(!memory_valid(base + 3 * P + 7, 1, 0));
    *(unsigned char *)base = 31;
    *(unsigned char *)(base + 2 * P) = 47;
    CHECK(protect(base + P, P, 1) == 0);
    CHECK(discard(base, 3 * P) < 0 && *(unsigned char *)base == 31);
    CHECK(discard(base + 4 * P, P) < 0);
    CHECK(discard(base + P, 1) == 0);
    CHECK(memory_valid(base, 2 * P, 0) && !memory_valid(base, 2 * P, 1));
    readonly(base + P);
    CHECK(unmap(base, P) < 0 && resize(base, P, 2 * P, 1) < 0);
    CHECK(set_break(base + P) == base + P);
    CHECK(!memory_valid(base + P, 1, 0));
    CHECK(discard(base + P, P) < 0);
    inaccessible(base + P);
    CHECK(set_break(base + 80 * M) == base + 80 * M);
    CHECK(memory_valid(base, 80 * M, 1));
    CHECK(*(unsigned char *)base == 31 && *(unsigned char *)(base + 2 * P) == 0);
    CHECK(discard(base, P) == 0 && *(unsigned char *)base == 0);
    *(unsigned char *)(base + 80 * M - 1) = 18;
    CHECK(set_break(base + 512 * M) == base + 80 * M);
    CHECK(set_break(base) == base);
    CHECK(!memory_valid(base, 1, 0));
    memory_reset();
}

static void reclaim(void) {
    word p = mapping(5 * P, 3);
    unsigned char *data = (void *)p;
    memset(data, 47, 5 * P);
    CHECK(discard(p, 0) == 0);
    CHECK(discard(p + 1, P) == -22 && discard(p + 1, 0) == -22);
    CHECK(discard(ULONG_MAX - P + 1, P) == -22 && discard(p, ULONG_MAX) == -22);
    CHECK(discard(p - P, P + 1) < 0 && discard(p + 4 * P, P + 1) < 0);
    CHECK(call(233, p, P, 99, 0, 0, 0) == -22);
    CHECK(discard(p + P, P + 1) == 0 && memory_valid(p, 5 * P, 1));
    for (word i = 0; i < 5 * P; ++i)
        CHECK(data[i] == (i >= P && i < 3 * P ? 0 : 47));
    data[P] = 85;
    CHECK(protect(p + P, P, 1) == 0 && discard(p + P, P) == 0);
    CHECK(!data[P] && !memory_valid(p + P, P, 1));
    readonly(p + P);
    CHECK(protect(p + 3 * P, P, 0) == 0 && discard(p + 3 * P, P) == 0);
    inaccessible(p + 3 * P);
    CHECK(protect(p + 3 * P, P, 3) == 0 && !data[3 * P]);
    CHECK(unmap(p + 2 * P, P) == 0 && discard(p + 2 * P, P) < 0);
    CHECK(discard(p, 5 * P) < 0 && data[0] == 47 && data[4 * P] == 47);
    memory_reset();

    CHECK(memory_file(0) < 0 && memory_file(ULONG_MAX) < 0);
    long file = memory_file(2 * P);
    CHECK(file > 0);
    p = (word)file;
    *(unsigned char *)p = 17;
    CHECK(protect(p, P, 1) == 0 && discard(p, P) == -22);
    CHECK(protect(p, P, 3) == 0 && discard(p + P, P) == -22);
    file = resize(p, 2 * P, 6 * P, 1);
    CHECK(file > 0 && (word)file != p && discard((word)file, 2 * P) == -22);
    CHECK(*(unsigned char *)file == 17);
    memory_reset();
}

static void remaps(void) {
    word p = mapping(1, 3);
    *(unsigned char *)p = 201;
    CHECK(resize(p, 1, 2 * P, 0) == (long)p && memory_valid(p, 2 * P, 1));
    CHECK(*(unsigned char *)(p + P) == 0);
    CHECK(resize(p, 2 * P, 0, 0) < 0 && resize(p, 2 * P, ULONG_MAX, 0) < 0);
    CHECK(resize(p, 2 * P, P, 4) < 0 && resize(p, 3 * P, P, 1) < 0);
    CHECK(resize(p, 2 * P, 5 * P, 0) < 0);
    CHECK(protect(p, 2 * P, 1) == 0);
    long rc = resize(p, 2 * P, 5 * P, 1);
    CHECK(rc > 0 && (word)rc != p && !memory_valid(p, 1, 0));
    p = (word)rc;
    CHECK(memory_valid(p, 5 * P, 0) && !memory_valid(p, 1, 1));
    CHECK(*(unsigned char *)p == 201 && *(unsigned char *)(p + 5 * P - 1) == 0);
    readonly(p);
    CHECK(resize(p, 5 * P, P, 0) == (long)p && !memory_valid(p + P, 1, 0));
    CHECK(protect(p, P, 0) == 0 && resize(p, P, 6 * P, 1) < 0);
    CHECK(unmap(p, P) == 0);
    memory_reset();
}

static word resident(word p, word n, word step) {
    unsigned char *state = calloc(n / step, 1);
    CHECK(state && mincore((void *)p, n, (void *)state) == 0);
    word total = 0;
    for (word i = 0; i < n / step; ++i) total += (state[i] & 1) * step;
    free(state);
    return total;
}

static void residency(void) {
    word n = 64 * M, p = mapping(n, 3), step = (word)sysconf(_SC_PAGESIZE);
    CHECK(step && P % step == 0);
    volatile unsigned char *data = (void *)p;
    word before = resident(p, n, step);
    for (word i = 0; i < n; i += step) data[i] = 77;
    word dirty = resident(p, n, step);
    CHECK(discard(p + M, n - 2 * M) == 0);
    word after = resident(p, n, step);
    for (word i = 0; i < n; i += step) {
        CHECK(data[i] == (i < M || i >= n - M ? 77 : 0));
        data[i] = 19;
    }
    printf("Resident bytes reserved=%lu dirty=%lu discarded=%lu reused=%lu\n",
           before, dirty, after, resident(p, n, step));
    memory_reset();
}

static void pressure(void) {
    word p = mapping(128 * M, 0);
    CHECK(protect(p, P, 3) == 0 && protect(p + 128 * M - P, P, 3) == 0);
    *(unsigned char *)p = 123;
    *(unsigned char *)(p + 128 * M - 1) = 92;
    CHECK(unmap(p + P, 128 * M - 2 * P) == 0);
    CHECK(*(unsigned char *)p == 123 && *(unsigned char *)(p + 128 * M - 1) == 92);
    memory_reset();

    p = mapping(8194 * P, 0);
    word i = 0;
    while (i < 8194 && protect(p + i * P, P, 1) == 0) i += 2;
    CHECK(i > 64 && i < 8194);
    CHECK(!memory_valid(p + i * P, P, 0));
    CHECK(memory_valid(p + (i - 2) * P, P, 0));
    CHECK(protect(p, 8194 * P, 1) == 0 && memory_valid(p, 8194 * P, 0));
    CHECK(unmap(p, 8194 * P) == 0);
    word limit = memory_capacity();
    CHECK(limit >= 128 * M && !(limit % P));
    word length = limit < 2048ul * M ? limit : 2048ul * M;
    p = mapping(length, 0);
    CHECK(call(222, 0, limit - length + P, 3, 0x22, ~0ul, 0) == -12);
    CHECK(call(222, 0, limit + 1, 3, 0x22, ~0ul, 0) < 0);
    CHECK(memory_file(1024ul * M + 1) < 0);
    CHECK(protect(p, P, 3) == 0 && protect(p + length - P, P, 3) == 0);
    *(unsigned char *)p = 43;
    *(unsigned char *)(p + length - 1) = 91;
    CHECK(!memory_valid(p + P, P, 1) && memory_valid(p + length - 1, 1, 1));
    word step = (word)sysconf(_SC_PAGESIZE);
    word live = resident(p, length, step);
    CHECK(live < 8 * M);
    CHECK(discard(p + length - P, P) == 0 && *(unsigned char *)(p + length - 1) == 0);
    CHECK(*(unsigned char *)p == 43 && unmap(p, length) == 0);
    printf("Host-sized mapping limit=%lu sparse=%lu resident=%lu\n", limit, length, live);
    memory_reset();
}

static void inheritance(void) {
    word p = mapping(P, 3), b = set_break(0);
    CHECK(set_break(b + P) == b + P);
    *(unsigned char *)p = 3;
    *(unsigned char *)b = 7;
    pid_t pid = fork();
    CHECK(pid >= 0);
    if (!pid) {
        CHECK(memory_valid(p, P, 1) && memory_valid(b, P, 1));
        CHECK(discard(p, P) == 0 && discard(b, P) == 0);
        CHECK(!*(unsigned char *)p && !*(unsigned char *)b);
        *(unsigned char *)p = 5;
        *(unsigned char *)b = 11;
        memory_reset();
        CHECK(!memory_valid(p, P, 0) && !memory_valid(b, P, 0));
        _exit(0);
    }
    int status;
    CHECK(waitpid(pid, &status, 0) == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0);
    CHECK(*(unsigned char *)p == 3 && *(unsigned char *)b == 7);
    memory_reset();
    CHECK(!memory_valid(p, P, 0) && !memory_valid(b, P, 0));
    memory_reset();
}

int main(void) {
    boundaries();
    protections();
    heap_test();
    reclaim();
    remaps();
    residency();
    pressure();
    inheritance();
    puts("PASS demand-backed 16 KiB pages, bounds, protections, unmap, brk, mremap, fork and reset");
    return 0;
}
