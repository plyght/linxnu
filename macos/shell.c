#include "port.h"
#include "address.h"
#ifdef SESSION
#include "session.h"
#include <limits.h>
#endif
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

typedef unsigned long word;
enum { PAGE = 16384, STACK = 4 << 20 };
extern unsigned char ash_text[] __asm__("_ash_text");
extern unsigned char ash_text_end[] __asm__("_ash_text_end");
extern unsigned char ash_data[] __asm__("_ash_data");
extern unsigned char ash_data_end[] __asm__("_ash_data_end");
extern unsigned char ash_start[] __asm__("_ash_start");
extern long enter_ash(word *) __asm__("_enter_ash");
long ash_syscall(const word *) __asm__("_ash_syscall");

static unsigned char *stack;
static service_fn dispatch;
static int interactive;
static int exit_status = 125;

static int inside(word p, word n, word base, word length) {
    return p >= base && n <= length && p - base <= length - n;
}

#ifdef DISTRO
#include "distro.h"
#ifdef PLAN
#include "../loader/runtime.h"
#elif defined(GLIBC)
#include "glibc.h"
#endif
#endif

static int valid(word p, word n, int write_access) {
#ifdef DISTRO
    if (write_access && distro_readonly(p, n)) return 0;
#ifdef GLIBC
    if (write_access && glibc_readonly(p, n)) return 0;
#endif
#endif
#ifdef BUNDLE
    if (inside(p, n, (word)stack, STACK) || active_range(p, n, write_access)) return 1;
#else
    if (inside(p, n, (word)stack, STACK) ||
        inside(p, n, (word)ash_data, (word)ash_data_end - (word)ash_data)) return 1;
    if (!write_access && inside(p, n, (word)ash_text, (word)ash_text_end - (word)ash_text)) return 1;
#endif
    return memory_valid(p, n, write_access);
}

static long memory(const word *r) {
#ifdef DISTRO
    if (r[8] == 226 && r[2] == 1 && (r[0] == (word)ash_data || r[0] == (word)distro_ld_data))
        return distro_protect(r[0], r[1]);
#endif
    return memory_call(r);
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
#ifdef GLIBC
    long result;
    if (glibc_call(r, &result)) return result;
#endif
#ifdef SESSION
    if (r[8] != 214 && r[8] != 215 && r[8] != 216 && r[8] != 222 && r[8] != 226)
        return session_call(r);
#endif
    switch (r[8]) {
    case 17: case 23: case 24: case 25: case 29: case 35: case 56: case 57:
    case 61: case 62: case 63: case 64: case 67: case 73: case 80: case 96: case 113: case 160:
    case 172: case 173: case 174: case 175: case 176: case 177: case 178:
        return dispatch(r, valid, receive, send_bytes);
    case 65: case 66: return vectors(r);
    case 214: case 215: case 216: case 222: case 226: return memory(r);
    default: return -38;
    }
}

#ifdef SESSION
extern unsigned char distro_context[] __asm__("_distro_context");

static word *session_stack(void) {
    const struct launch *launch = session_args();
    unsigned char *cursor = stack + STACK - 16;
    arc4random_buf(cursor, 16);
    const word random_bytes = (word)cursor;
    cursor -= launch->used;
    memcpy(cursor, launch->data, launch->used);
    word info[SESSION_ARGS + 3];
    unsigned used = 0;
    info[used++] = launch->argc;
    for (unsigned i = 0; i < launch->argc; ++i)
        info[used++] = (word)cursor + launch->offsets[i];
    info[used++] = 0;
    for (unsigned i = 0; i < launch->envc; ++i)
        info[used++] = (word)cursor + launch->offsets[launch->argc + i];
    info[used++] = 0;
#ifdef BUNDLE
    const unsigned char *program = (const unsigned char *)images[0].text;
    word entry = images[0].text + active->entry;
#else
    const unsigned char *program = ash_text;
    word entry = (word)distro_entry;
#endif
    const word aux[] = {
        3, (word)program + 64, 4, 56, 5, program[56], 6, PAGE,
        7, (word)distro_ld, 9, entry,
        11, 0, 12, 0, 13, 0, 14, 0, 16, 3, 17, 100, 23, 0, 25, random_bytes,
        31, info[1], 0, 0
    };
    word *sp = (word *)(((word)cursor - used * sizeof(word) - sizeof aux) & ~15ul);
    memcpy(sp, info, used * sizeof(word));
    memcpy(sp + used, aux, sizeof aux);
    return sp;
}

static int run_processes(int channel) {
    if (session_begin(channel, interactive, valid)) return 125;
    size_t bytes = (word)ash_data_end - (word)ash_data;
    unsigned char *original = malloc(bytes);
    if (!original) return 125;
    memcpy(original, ash_data, bytes);
    for (;;) {
#ifdef BUNDLE
        if (!select_program(session_args()->program)) return 125;
#endif
        long status = enter_ash(session_stack());
#ifdef BUNDLE
        if (!glibc_complete()) return 125;
#endif
        if (distro_relro != 3) return 125;
        if (status != LONG_MIN) return (int)(status & 255);
        if (mprotect(ash_data, bytes, PROT_READ | PROT_WRITE)) return 125;
        memcpy(ash_data, original, bytes);
        memset(distro_context, 0, 16);
        distro_relro = 0;
        memory_reset();
        memset(stack, 0, STACK);
    }
}
#endif

static int execute(linux_uname_fn identity, service_fn service, syscall_fn linux_call) {
    (void)linux_call;
    (void)identity;
    dispatch = service;
#ifdef SESSION
    exit_status = session_server(linux_call, run_processes);
    return exit_status < 0;
#else
    unsigned char *top = stack + STACK;
#ifdef GLIBC
    word *sp = glibc_stack(top);
#else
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
#endif
    if (interactive)
        fputs("Files stay in Linux RAM until you type exit. Only shell builtins are available.\n", stderr);
    exit_status = (int)(enter_ash(sp) & 255);
    return 0;
#endif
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
#if defined(GLIBC) && !defined(SESSION)
    if (!glibc_init(argc, argv)) return 64;
#else
    if (argc > 2 || (argc == 2 && strcmp(argv[1], "--console"))) {
        fputs("Usage: native-shell [--console]\n", stderr);
        return 64;
    }
    interactive = argc == 2 || isatty(STDIN_FILENO);
#endif
    size_t size = 96ul << 20;
    void *arena = calloc(1, size);
    size_t total = STACK + 3 * PAGE;
    void *mapping = mmap(NULL, total, PROT_NONE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (!arena || mapping == MAP_FAILED) return 125;
    stack = (unsigned char *)(((word)mapping + 2 * PAGE - 1) & ~(word)(PAGE - 1));
    if (mprotect(stack, STACK, PROT_READ | PROT_WRITE)) return 125;
    long switches = linxnu_run(arena, size, log_message, now, execute);
    memory_reset();
    munmap(mapping, total);
    free(arena);
    if (switches <= 0) {
        fwrite(log_buffer, 1, used, stderr);
        return 125;
    }
#if defined(GLIBC) && !defined(SESSION)
    if (!glibc_complete()) return 125;
#elif defined(DISTRO) && !defined(SESSION)
    if (distro_relro != 3) return 125;
#endif
    return exit_status;
}
