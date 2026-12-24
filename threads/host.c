#define _GNU_SOURCE
#include "../macos/port.h"
#include "../macos/address.h"
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <sched.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

typedef unsigned long word;
enum { PAGE = 16384, STACK = 4 << 20, THREADS = 16, STACK_LIMIT = 32 << 20 };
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

struct frame {
    word x[18], saved[12], nzcv, fpcr, fpsr, sp;
    _Alignas(16) unsigned char vectors[512];
};

_Static_assert(offsetof(struct frame, sp) == 264 && sizeof(struct frame) == 784, "guest ABI");

struct thread {
    word tls, shadow, host_sp;
    word tid, clear, sigmask, low, high;
    struct frame frame;
    pthread_t pthread;
    int finished;
};

_Static_assert(offsetof(struct thread, shadow) == 8 && offsetof(struct thread, host_sp) == 16,
               "thread ABI");

struct waiter {
    word address;
    uint32_t bits;
    int ready;
    pthread_cond_t cond;
    struct waiter *next;
};

_Thread_local struct thread *self __asm__("_thread_owner");
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t drained = PTHREAD_COND_INITIALIZER;
static struct thread children[THREADS];
static struct waiter *waiters;
static int active, legacy, exiting;
static long group_status;
static word waits, wakes, moves, timeouts, races, clones, clone3s, cleared;
static word sequence = 1;

extern long enter_thread(struct thread *, word, const struct frame *) __asm__("_enter_thread");
long thread_service(struct frame *) __asm__("_thread_service");

static long wake(word address, int count, uint32_t bits) {
    int woken = 0;
    for (struct waiter *w = waiters; w && woken < count; w = w->next) {
        if (!w->ready && w->address == address && (bits & w->bits)) {
            w->ready = 1;
            pthread_cond_signal(&w->cond);
            ++woken;
        }
    }
    wakes += woken;
    return woken;
}

static int get_deadline(word p, int absolute, struct timespec *until) {
    if (!valid(p, 16, 0)) return -14;
    int64_t values[2];
    memcpy(values, (void *)p, 16);
    if (values[0] < 0 || values[0] > INT64_MAX / 2 || (uint64_t)values[1] >= 1000000000) return -22;
    *until = (struct timespec){values[0], values[1]};
    if (absolute) return 0;
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return -5;
    until->tv_sec += now.tv_sec;
    until->tv_nsec += now.tv_nsec;
    if (until->tv_nsec >= 1000000000) {
        until->tv_nsec -= 1000000000;
        until->tv_sec++;
    }
    return 0;
}

static int timed_wait(pthread_cond_t *cond, const struct timespec *until, int realtime) {
    if (realtime) return pthread_cond_timedwait(cond, &lock, until);
#ifdef __APPLE__
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return EINVAL;
    struct timespec left = {until->tv_sec - now.tv_sec, until->tv_nsec - now.tv_nsec};
    if (left.tv_nsec < 0) {
        left.tv_sec--;
        left.tv_nsec += 1000000000;
    }
    if (left.tv_sec < 0) return ETIMEDOUT;
    return pthread_cond_timedwait_relative_np(cond, &lock, &left);
#else
    return pthread_cond_clockwait(cond, &lock, CLOCK_MONOTONIC, until);
#endif
}

static long futex(const word *r) {
    word addr = r[0], command = r[1] & ~384ul;
    int realtime = !!(r[1] & 256);
    if (realtime && command != 9) return -38;
    if (addr & 3) return -22;
    if (!valid(addr, 4, 0)) return -14;
    uint32_t bits = command == 9 || command == 10 ? (uint32_t)r[5] : UINT32_MAX;
    if (!bits) return -22;
    if (command == 1 || command == 10) return wake(addr, (int)r[2], bits);
    if (command == 3 || command == 4) {
        if ((r[4] & 3) || addr == r[4] || (int)r[2] < 0 || (int)r[3] < 0) return -22;
        if (!valid(r[4], 4, 0)) return -14;
        if (command == 4 && __atomic_load_n((uint32_t *)addr, __ATOMIC_ACQUIRE) != (uint32_t)r[5])
            return -11;
        long woken = wake(addr, (int)r[2], UINT32_MAX);
        int moved = 0;
        for (struct waiter *w = waiters; w && moved < (int)r[3]; w = w->next) {
            if (w->ready || w->address != addr) continue;
            w->address = r[4];
            ++moved;
        }
        moves += moved;
        return woken + moved;
    }
    if (command != 0 && command != 9) return -38;
    struct timespec until;
    if (r[3]) {
        int rc = get_deadline(r[3], command == 9, &until);
        if (rc) return rc;
    }
    if (__atomic_load_n((uint32_t *)addr, __ATOMIC_ACQUIRE) != (uint32_t)r[2]) {
        races++;
        return -11;
    }
    struct waiter w = {.address = addr, .bits = bits};
    if (pthread_cond_init(&w.cond, NULL)) return -12;
    waits++;
    struct waiter **slot = &waiters;
    while (*slot) slot = &(*slot)->next;
    *slot = &w;
    int rc = 0;
    while (!w.ready && !exiting && !rc) {
        if (r[3]) rc = timed_wait(&w.cond, &until, realtime);
        else rc = pthread_cond_wait(&w.cond, &lock);
    }
    slot = &waiters;
    while (*slot != &w) slot = &(*slot)->next;
    *slot = w.next;
    pthread_cond_destroy(&w.cond);
    if (w.ready) return 0;
    if (rc == ETIMEDOUT) {
        timeouts++;
        return -110;
    }
    return -4;
}

static void clear_tid(struct thread *t) {
    if (t->clear && valid(t->clear, 4, 1)) {
        __atomic_store_n((uint32_t *)t->clear, 0, __ATOMIC_RELEASE);
        wake(t->clear, 1, UINT32_MAX);
        cleared++;
    }
}

static void *run_child(void *value) {
    struct thread *child = value;
    self = child;
    pthread_mutex_lock(&lock);
    int run = !exiting;
    pthread_mutex_unlock(&lock);
    if (run) enter_thread(child, 0, &child->frame);
    pthread_mutex_lock(&lock);
    clear_tid(child);
    child->finished = 1;
    if (!--active) pthread_cond_signal(&drained);
    pthread_mutex_unlock(&lock);
    return NULL;
}

static int busy(word low, word high) {
    for (int i = 0; i < THREADS; ++i) {
        struct thread *c = &children[i];
        if (c->tid && !c->finished && low < c->high && high > c->low) return 1;
    }
    return 0;
}

static long change_memory(const word *r) {
    if (r[1] <= 1ul << 30) {
        word length = page_end(r[1]);
        if (r[0] <= ULONG_MAX - length && busy(r[0], r[0] + length)) return -16;
    }
    return memory_call(r);
}

struct clone_args {
    word flags, pidfd, ctid, ptid, signal, stack, size, tls, set_tid, set_tid_size, cgroup;
};

static long clone_thread(const word *r, const struct frame *frame) {
    if (legacy && r[8] == 435) return -38;
    struct clone_args a = {0};
    if (r[8] == 435) {
        if (r[1] < 64 || r[1] > sizeof a) return -22;
        if (!valid(r[0], r[1], 0)) return -14;
        memcpy(&a, (const void *)r[0], r[1]);
        if (a.size < PAGE || a.size > STACK_LIMIT || (a.stack % PAGE)) return -22;
    } else {
        a.flags = r[0];
        a.stack = r[1];
        a.ptid = r[2];
        a.tls = r[3];
        a.ctid = r[4];
    }
    if ((a.flags & ~0x1000000ul) != 0x3d0f00 || a.signal || a.set_tid_size || a.cgroup) return -22;
    if (a.size > ULONG_MAX - a.stack) return -22;
    word top = a.stack + a.size;
    if (top % 16 || top < PAGE || !memory_valid(top - PAGE, PAGE, 1) ||
        ((a.ptid | a.ctid) & 3) || a.tls % 16 || !inside(a.tls, 16, top, PAGE) ||
        !inside(a.ptid, 4, top, PAGE) || !inside(a.ctid, 4, top, PAGE) ||
        !memory_valid(a.ptid, 4, 1) || !memory_valid(a.ctid, 4, 1) || !memory_valid(a.tls, 16, 1))
        return -14;
    word low = a.stack, high = a.tls + 16;
    if (high < a.ptid + 4) high = a.ptid + 4;
    if (high < a.ctid + 4) high = a.ctid + 4;
    high = page_end(high);
    if (!a.size) {
        low = top & ~(word)(PAGE - 1);
        while (low >= PAGE && memory_valid(low - PAGE, PAGE, 1)) {
            low -= PAGE;
            if (top - low > STACK_LIMIT) return -22;
        }
    }
    if (busy(low, high)) return -16;
    if (sequence == INT_MAX) return -11;
    struct thread *child = NULL;
    for (int i = 0; i < THREADS; ++i) {
        if (children[i].tid && !children[i].finished) continue;
        child = &children[i];
        if (child->tid && pthread_join(child->pthread, NULL)) return -11;
        break;
    }
    if (!child) return -11;
    *child = (struct thread){.tls = a.tls, .shadow = self->shadow, .tid = ++sequence, .clear = a.ctid,
                             .sigmask = self->sigmask, .low = low, .high = high};
    child->frame = *frame;
    child->frame.x[0] = 0;
    child->frame.sp = top - 16;
    memcpy((void *)child->frame.sp, (const void *)frame->sp, sizeof(word));
    if (pthread_create(&child->pthread, NULL, run_child, child)) {
        *child = (struct thread){0};
        return -11;
    }
    __atomic_store_n((uint32_t *)a.ptid, (uint32_t)child->tid, __ATOMIC_RELEASE);
    if (a.flags & 0x1000000ul)
        __atomic_store_n((uint32_t *)a.ctid, (uint32_t)child->tid, __ATOMIC_RELEASE);
    if (r[8] == 435) ++clone3s;
    else ++clones;
    ++active;
    return (long)child->tid;
}

static long signal_mask(const word *r) {
    if (r[3] != 8 || (r[1] && r[0] > 2)) return -22;
    if ((r[1] && !valid(r[1], 8, 0)) || (r[2] && !valid(r[2], 8, 1))) return -14;
    word mask = 0;
    if (r[1]) memcpy(&mask, (void *)r[1], 8);
    if (r[2]) memcpy((void *)r[2], &self->sigmask, 8);
    if (r[1]) {
        mask &= ~((1ul << 8) | (1ul << 18));
        if (r[0] == 0) self->sigmask |= mask;
        else if (r[0] == 1) self->sigmask &= ~mask;
        else self->sigmask = mask;
    }
    return 0;
}

static long syscall_locked(const word *r, const struct frame *frame) {
    long rc;
    if (glibc_call(r, &rc)) return rc;
    switch (r[8]) {
    case 29: return -25;
    case 64:
        if (r[0] != 1 && r[0] != 2) return -9;
        if (r[2] > 65536 || !valid(r[1], r[2], 0)) return -14;
        return write((int)r[0], (void *)r[1], r[2]);
    case 93: return (long)r[0];
    case 94:
        exiting = 1;
        group_status = (long)r[0];
        for (struct waiter *w = waiters; w; w = w->next) pthread_cond_signal(&w->cond);
        return group_status;
    case 96:
        if (r[0] && (!valid(r[0], 4, 1) || r[0] & 3)) return -14;
        self->clear = r[0];
        return (long)self->tid;
    case 98: return futex(r);
    case 113: {
        struct timespec ts;
        if (!valid(r[1], 16, 1)) return -14;
        if (r[0] > 1 || clock_gettime(r[0] ? CLOCK_MONOTONIC : CLOCK_REALTIME, &ts)) return -22;
        int64_t values[] = {ts.tv_sec, ts.tv_nsec};
        memcpy((void *)r[1], values, 16);
        return 0;
    }
    case 135: return signal_mask(r);
    case 172: return 1;
    case 178: return (long)self->tid;
    case 214: case 222: return memory_call(r);
    case 215: case 216: case 226: return change_memory(r);
    case 220: case 435: return clone_thread(r, frame);
    default: return -38;
    }
}

long thread_service(struct frame *frame) {
    pthread_mutex_lock(&lock);
    word *r = frame->x;
    if (!exiting && r[8] == 124) {
        pthread_mutex_unlock(&lock);
        return sched_yield() ? -5 : 0;
    }
    long rc = exiting ? group_status : syscall_locked(r, frame);
    if (exiting) {
        r[8] = 93;
        rc = group_status;
    }
    pthread_mutex_unlock(&lock);
    return rc;
}

int main(int argc, char **argv) {
    (void)distro_protect;
    if (argc > 1 && !strcmp(argv[1], "--legacy")) {
        legacy = 1;
        --argc;
        ++argv;
    }
    if ((argc != 1 && (argc != 2 || strcmp(argv[1], "group"))) || !glibc_init(argc, argv)) return 64;
    size_t length = STACK + 3 * PAGE;
    void *map = mmap(NULL, length, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (map == MAP_FAILED) return 125;
    stack = (void *)(((word)map + 2 * PAGE - 1) & ~(word)(PAGE - 1));
    if (mprotect(stack, STACK, PROT_READ | PROT_WRITE)) return 125;
    struct thread main_context = {.tid = 1};
    self = &main_context;
    long rc = enter_thread(self, (word)glibc_stack(stack + STACK), NULL);
    pthread_mutex_lock(&lock);
    clear_tid(self);
    while (active) pthread_cond_wait(&drained, &lock);
    if (exiting) rc = group_status;
    pthread_mutex_unlock(&lock);
    for (int i = 0; i < THREADS; ++i)
        if (children[i].tid && pthread_join(children[i].pthread, NULL)) return 125;
    fprintf(stderr, "status=%ld clone3=%lu clone=%lu waits=%lu wakes=%lu moves=%lu timeout=%lu eagain=%lu clears=%lu\n",
            rc, clone3s, clones, waits, wakes, moves, timeouts, races, cleared);
    memory_reset();
    munmap(map, length);
    return glibc_complete() && !waiters ? (int)rc : 125;
}
