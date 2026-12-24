#include "port.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

typedef unsigned long word;
enum { PAGE = 16384, STACK = 4 << 20, COUNT = 1024, POOL = COUNT * PAGE };
extern unsigned char ash_text[] __asm__("_ash_text");
extern unsigned char ash_text_end[] __asm__("_ash_text_end");
extern unsigned char ash_data[] __asm__("_ash_data");
extern unsigned char ash_data_end[] __asm__("_ash_data_end");
extern unsigned char ash_start[] __asm__("_ash_start");
extern long enter_ash(word *) __asm__("_enter_ash");
long ash_syscall(const word *) __asm__("_ash_syscall");

static unsigned char *pool, *stack;
static unsigned char mapped[COUNT];
static service_fn dispatch;
static int interactive;
static int exit_status = 125;

static int inside(word p, word n, word base, word length) {
    return p >= base && n <= length && p - base <= length - n;
}

#ifdef DISTRO
#include "distro.h"
#endif

static int valid(word p, word n, int write_access) {
#ifdef DISTRO
    if (write_access && distro_readonly(p, n)) return 0;
#endif
    if (inside(p, n, (word)stack, STACK) ||
        inside(p, n, (word)ash_data, (word)ash_data_end - (word)ash_data)) return 1;
    if (!write_access && inside(p, n, (word)ash_text, (word)ash_text_end - (word)ash_text)) return 1;
    if (!inside(p, n, (word)pool, POOL)) return 0;
    word offset = p - (word)pool;
    for (word i = offset / PAGE; i * PAGE < offset + n; ++i)
        if (mapped[i] != 2) return 0;
    return 1;
}

static long memory(const word *r) {
    if (!r[1] || r[1] > POOL) return -22;
#ifdef DISTRO
    if (r[8] == 226 && r[2] == 1) return distro_protect(r[0], r[1]);
#endif
    word count = (r[1] + PAGE - 1) / PAGE;
    word index = 0, nr = r[8];
    word prot = nr == 215 ? 0 : r[2];
    if (prot != 0 && prot != 3) return -13;
    if (nr == 222) {
        if (r[0] || r[3] != 0x22 || (int)r[4] != -1 || r[5]) return -22;
        word run = 0;
        for (word i = 0; i < COUNT; ++i) {
            run = mapped[i] ? 0 : run + 1;
            if (run == count) { index = i + 1 - run; break; }
        }
        if (run != count) return -12;
    } else {
        if (!inside(r[0], count * PAGE, (word)pool, POOL) || r[0] % PAGE) return -22;
        index = (r[0] - (word)pool) / PAGE;
        for (word i = index; i < index + count; ++i)
            if (!mapped[i]) return -12;
    }
    unsigned char *p = pool + index * PAGE;
    if (nr == 215) {
        if (mprotect(p, count * PAGE, PROT_READ | PROT_WRITE)) return -12;
        memset(p, 0, count * PAGE);
    }
    if (mprotect(p, count * PAGE, prot ? PROT_READ | PROT_WRITE : PROT_NONE)) return -12;
    memset(mapped + index, nr == 215 ? 0 : prot ? 2 : 1, count);
    return nr == 222 ? (long)p : 0;
}

static long receive(unsigned char *dst) {
    if (!dst) return 1;
    int c = getchar();
    if (c == EOF) return ferror(stdin) ? -5 : 0;
    *dst = (unsigned char)c;
    return 1;
}

static void send_bytes(int fd, const char *p, int n) {
    FILE *out = fd == 1 ? stdout : stderr;
    if (fwrite(p, 1, n, out) != (size_t)n || fflush(out)) exit(125);
}

static long vectors(const word *r) {
    if (r[2] > 64 || !valid(r[1], 16 * r[2], 0)) return -14;
    long total = 0;
    for (word i = 0; i < r[2]; ++i) {
        word args[9] = {r[0]};
        memcpy(args + 1, (const void *)(r[1] + 16 * i), 16);
        if (!args[2]) continue;
        args[8] = r[8] - 2;
        long n = dispatch(args, valid, receive, send_bytes);
        if (n < 0) return total ? total : n;
        total += n;
        if ((word)n < args[2]) break;
    }
    return total;
}

long ash_syscall(const word *r) {
    switch (r[8]) {
    case 17: case 23: case 24: case 25: case 29: case 35: case 56: case 57:
    case 62: case 63: case 64: case 73: case 96: case 113: case 160:
    case 172: case 173: case 174: case 175: case 176: case 177: case 178:
        return dispatch(r, valid, receive, send_bytes);
    case 65: case 66: return vectors(r);
    case 214: return 0;
    case 215: case 222: case 226: return memory(r);
    default: return -38;
    }
}

static int execute(linux_uname_fn identity, service_fn service) {
    (void)identity;
    dispatch = service;
    unsigned char *top = stack + STACK;
    const char *strings[] = {"/bin/sh", interactive ? "-i" : "-s", "HOME=/", "PATH=/bin", "PS1=linxnu> "};
    word address[5];
    unsigned char *cursor = top - 16;
    for (size_t i = 0; i < sizeof strings / sizeof *strings; ++i) {
        size_t n = strlen(strings[i]) + 1;
        cursor -= n;
        memcpy(cursor, strings[i], n);
        address[i] = (word)cursor;
    }
    arc4random_buf(top - 16, 16);
    const word initial[] = {
        2, address[0], address[1], 0, address[2], address[3], address[4], 0,
        3, (word)ash_text + 64, 4, 56, 5, ash_text[56], 6, PAGE,
#ifdef DISTRO
        7, (word)distro_ld, 9, (word)distro_entry,
#else
        9, (word)ash_start,
#endif
        11, 0, 12, 0, 13, 0, 14, 0, 16, 3, 17, 100, 23, 0, 25, (word)top - 16,
        31, address[0], 0, 0
    };
    word *sp = (word *)(((word)cursor - sizeof initial) & ~15ul);
    memcpy(sp, initial, sizeof initial);
    if (interactive)
        fputs("Files stay in Linux RAM until you type exit. Only shell builtins are available.\n", stderr);
    exit_status = (int)(enter_ash(sp) & 255);
    return 0;
}

static unsigned long long now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return 1000000000ull * t.tv_sec + t.tv_nsec;
}

static char log_buffer[16384];
static size_t used;

static void log_message(const char *p, int n) {
    if (n > 0 && (size_t)n <= sizeof log_buffer - used) {
        memcpy(log_buffer + used, p, n);
        used += n;
    }
}

int main(int argc, char **argv) {
    if (argc > 2 || (argc == 2 && strcmp(argv[1], "--console"))) {
        fputs("Usage: native-shell [--console]\n", stderr);
        return 64;
    }
    interactive = argc == 2 || isatty(STDIN_FILENO);
    size_t size = 96ul << 20;
    void *arena = calloc(1, size);
    size_t total = POOL + STACK + 3 * PAGE;
    void *mapping = mmap(NULL, total, PROT_NONE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (!arena || mapping == MAP_FAILED) return 125;
    pool = (unsigned char *)(((word)mapping + PAGE - 1) & ~(word)(PAGE - 1));
    stack = pool + POOL + PAGE;
    if (mprotect(stack, STACK, PROT_READ | PROT_WRITE)) return 125;
    long switches = linxnu_run(arena, size, log_message, now, execute);
    munmap(mapping, total);
    free(arena);
    if (switches <= 0) {
        fwrite(log_buffer, 1, used, stderr);
        return 125;
    }
#ifdef DISTRO
    if (distro_relro != 3) return 125;
#endif
    return exit_status;
}
