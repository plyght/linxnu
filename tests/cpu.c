typedef unsigned long word;
typedef unsigned long long ns;
enum { FILTER = 0x10000000, BLEND, PID };
struct task {
    unsigned kind, count, passes;
    const unsigned *input;
    unsigned *pixels;
    word result;
};

#ifdef LINXNU_CPU_CLIENT
extern long request(word, word, word, word, word, word, word);
__asm__(".text\n"
        ".globl _start\n"
        "_start:\n"
        "cbz x0,1f\n"
        "b workload\n"
        "1: mov x0,sp\n"
        "b 2f\n"
        "request:\n"
        "str x30,[sp,#-16]!\n"
        "mov x8,x6\n"
        "svc #0\n"
        "ldr x30,[sp],#16\n"
        "ret\n"
        "2: bl workload\n"
        "mov x6,#93\n"
        "b request\n");
#else
#include "../macos/port.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static syscall_fn linux_call;
#endif

__attribute__((noinline)) long workload(struct task *t) {
    const unsigned *restrict input = t->input;
    unsigned count = t->count, passes = t->passes;
    if (t->kind == FILTER) {
        word v = 0, sum = 0;
        for (unsigned i = 0; i < count; ++i) {
            v = (v * 63 + input[i & 1023]) >> 6;
            sum += v;
        }
        t->result = sum;
    } else if (t->kind == BLEND) {
        unsigned *restrict pixels = t->pixels;
        for (unsigned p = 0; p < passes; ++p)
            for (unsigned i = 0; i < count; ++i)
                pixels[i] = (pixels[i] >> 1) + (input[i] >> 1);
        t->result = pixels[0];
    } else if (t->kind == PID) {
        word sum = 0;
        for (unsigned i = 0; i < count; ++i) {
#ifdef LINXNU_CPU_CLIENT
            long pid = request(0, 0, 0, 0, 0, 0, 172);
#else
            long args[6] = {0};
            long pid = linux_call(172, args);
#endif
            if (pid != 1) return 1;
            sum += (word)pid;
        }
        t->result = sum;
    } else return 1;
    return 0;
}

#ifndef LINXNU_CPU_CLIENT
enum { ROUNDS = 6 };
static struct {
    _Alignas(16) unsigned char stack[1 << 20];
    struct task task;
} client;
static service_fn dispatch;
#ifdef LINXNU_CPU_NATIVE
enum { measure = 1 };
#else
enum { measure = 0 };
#endif
extern long direct(struct task *) __asm__("_ash_start");
extern long hosted(struct task *) __asm__("_enter_ash");
long cpu_syscall(const word *) __asm__("_ash_syscall");

static int deny(word p, word n, int writing) {
    (void)p;
    (void)n;
    (void)writing;
    return 0;
}

long cpu_syscall(const word *r) {
    return r[8] == 172 ? dispatch(r, deny, NULL, NULL) : -38;
}

static ns clock_ns(clockid_t id) {
    struct timespec t;
    if (clock_gettime(id, &t)) {
        perror("clock_gettime");
        exit(1);
    }
    return 1000000000ull * t.tv_sec + t.tv_nsec;
}

static ns now(void) {
    return clock_ns(CLOCK_MONOTONIC);
}

static double median(ns samples[ROUNDS]) {
    for (int i = 1; i < ROUNDS; ++i)
        for (int j = i; j && samples[j] < samples[j-1]; --j) {
            ns v = samples[j-1];
            samples[j-1] = samples[j];
            samples[j] = v;
        }
    return 0.5 * (samples[ROUNDS/2-1] + samples[ROUNDS/2]);
}

static int compare(const char *name, unsigned kind, unsigned count, unsigned passes,
                   unsigned *data, size_t length) {
    long (*run[])(struct task *) = {workload, hosted, direct};
    const char *labels[] = {kind == PID ? "direct LKL" : "host C", "hosted ELF", "direct ELF code"};
    int modes = kind == PID ? 2 : 3;
    ns wall[3][ROUNDS], cpu[3][ROUNDS];
    struct task local[2], *tasks[] = {&local[0], &client.task, &local[1]};
    for (int sample = -1; sample < ROUNDS; ++sample) {
        for (size_t i = 0; i < length; ++i) data[i] = 101u + 71237u * (unsigned)i + sample;
        for (int m = 0; m < modes; ++m) {
            *tasks[m] = (struct task){kind, count, passes, data, data + (m+1)*length, 0};
            if (kind == BLEND)
                for (size_t i = 0; i < length; ++i) tasks[m]->pixels[i] = ~data[i];
        }
        for (int i = 0; i < modes; ++i) {
            int m = (i + sample + modes) % modes;
            if (sample >= 3 && modes == 3) m = modes - 1 - m;
            ns start = now(), thread = clock_ns(CLOCK_THREAD_CPUTIME_ID);
            long status = run[m](tasks[m]);
            ns elapsed = clock_ns(CLOCK_THREAD_CPUTIME_ID) - thread, duration = now() - start;
            if (status || !tasks[m]->result || (kind == PID && tasks[m]->result != count) ||
                (kind == BLEND && tasks[m]->pixels[0] == ~data[0])) {
                fprintf(stderr, "%s %s failed in round %d, status %ld\n", name, labels[m], sample+1, status);
                return 1;
            }
            if (sample >= 0) {
                wall[m][sample] = duration;
                cpu[m][sample] = elapsed;
            }
        }
        for (int m = 1; m < modes; ++m)
            if (tasks[m]->result != tasks[0]->result ||
                (kind == BLEND && memcmp(tasks[m]->pixels, tasks[0]->pixels, length * sizeof(unsigned)))) {
                fprintf(stderr, "%s %s output differs in round %d\n", name, labels[m], sample+1);
                return 1;
            }
    }
    if (measure) {
        double scale = kind == PID ? count : 1e6;
        const char *units = kind == PID ? "ns/call" : "ms";
        printf("%s, %u x %u, medians of %d rounds with rotated order\n", name, count, passes, ROUNDS);
        for (int m = 0; m < modes; ++m)
            printf("  %-16s wall %9.3f %s  thread CPU %9.3f %s\n", labels[m],
                   median(wall[m])/scale, units, median(cpu[m])/scale, units);
    }
    return 0;
}

static int exercise(linux_uname_fn identity, service_fn service, syscall_fn call) {
    (void)identity;
    dispatch = service;
    linux_call = call;
    unsigned n = measure ? 8u << 20 : 4099;
    size_t stride = (n + 3u) & ~3u;
    unsigned *data = malloc(4 * stride * sizeof(unsigned));
    if (!data) return 1;
    int error = compare("integer filter", FILTER, measure ? 32u << 20 : 8193, 1, data, 1024) ||
                compare("array blend", BLEND, n, measure ? 12 : 3, data, stride) ||
                compare("Linux getpid", PID, measure ? 50000 : 257, 1, data, 0);
    free(data);
    return error;
}

static void output(const char *text, int length) {
    if (length > 0) fwrite(text, 1, (size_t)length, stderr);
}

int main(void) {
    size_t bytes = 96ul << 20;
    void *arena = calloc(1, bytes);
    if (!arena) return 1;
    long result = linxnu_run(arena, bytes, output, now, exercise);
    free(arena);
    if (result <= 0) return 1;
    puts("PASS exact ARM64 filter, array and Linux getpid results");
    return 0;
}
#endif
