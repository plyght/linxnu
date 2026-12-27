#define _GNU_SOURCE
#include <errno.h>
#include <linux/futex.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

enum { N = 6, LOOPS = 200, REUSE = 32 };
static _Thread_local volatile uint64_t cookie = 0x1beca55e;
static _Thread_local volatile uint64_t uninitialized;
static pthread_barrier_t barrier;
static pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t condition = PTHREAD_COND_INITIALIZER;
static pthread_once_t once = PTHREAD_ONCE_INIT;
static pthread_key_t key;
static int gate, started, count;
static _Atomic int status, initialized, destroyed, parked;
static uintptr_t observed[N];
static int tids[N];
static int value, destination;

static int sentinel(uint64_t input) {
    uint64_t shadow, vector, equal, tls;
    __asm__ volatile("mov x18,%4\n"
                     "fmov d16,%4\n"
                     "cmp x18,%4\n"
                     "mrs %3,tpidr_el0\n"
                     "mov x8,#124\n"
                     "svc #0\n"
                     "cset %2,eq\n"
                     "fmov %1,d16\n"
                     "mov %0,x18"
                     : "=&r"(shadow), "=&r"(vector), "=&r"(equal), "=&r"(tls)
                     : "r"(input) : "x0", "x8", "x18", "v16", "memory", "cc");
    return shadow == input && vector == input && equal && tls == (uintptr_t)__builtin_thread_pointer();
}

static int switch_byte(uint8_t index) {
    uint64_t result = 1;
    __asm__ volatile("mov x9,#9\n"
                     "mov x10,#10\n"
                     "cmp x9,#9\n"
                     "adr x18,1f\n"
                     "ldrb w15,[%1,xzr]\n"
                     "add x18,x18,x15,lsl #2\n"
                     "mov w16,#16\n"
                     "mov w17,#17\n"
                     "br x18\n"
                     "1:\n.rept 255\nadd %0,%0,#1\n.endr\n"
                     "nop\n"
                     "adr x12,1b\n"
                     "add x12,x12,x15,lsl #2\n"
                     "ccmp x9,#9,#0,eq\n"
                     "ccmp x10,#10,#0,eq\n"
                     "ccmp x16,#16,#0,eq\n"
                     "ccmp x17,#17,#0,eq\n"
                     "ccmp x18,x12,#0,eq\n"
                     "csel %0,%0,xzr,eq"
                     : "+&r"(result) : "r"(&index) : "x9", "x10", "x12", "x15", "x16", "x17", "x18", "memory", "cc");
    return result == 256u - index;
}

static int backward_switch(uint8_t index) {
    uint64_t result = 1;
    __asm__ volatile("b 2f\n"
                     "1:\n.rept 255\nadd %0,%0,#1\n.endr\n"
                     "b 3f\n"
                     "2:\n"
                     "adr x18,1b\n"
                     "ldrb w1,[%1,xzr]\n"
                     "add x18,x18,x1,lsl #2\n"
                     "br x18\n"
                     "3:\n"
                     "adr x12,1b\n"
                     "add x12,x12,x1,lsl #2\n"
                     "cmp x18,x12\n"
                     "csel %0,%0,xzr,eq"
                     : "+&r"(result) : "r"(&index) : "x1", "x12", "x18", "memory", "cc");
    return result == 256u - index;
}

static void init(void) {
    initialized++;
}

static void destroy(void *p) {
    if (p != (void *)&cookie) status = 40;
    destroyed++;
}

static void *worker(void *value_arg) {
    uintptr_t i = (uintptr_t)value_arg;
    if (cookie != 0x1beca55e || uninitialized) status = 41;
    uint64_t mine = 0x71230000 + i;
    cookie = mine;
    uninitialized = i + 5;
    observed[i] = (uintptr_t)&cookie;
    tids[i] = (int)syscall(SYS_gettid);
    if (tids[i] <= 1) status = 42;
    if (pthread_once(&once, init) || pthread_setspecific(key, (void *)&cookie)) status = 43;
    sigset_t mask;
    sigemptyset(&mask);
    sigaddset(&mask, i % 2 ? SIGUSR1 : SIGUSR2);
    if (pthread_sigmask(SIG_SETMASK, &mask, NULL)) status = 44;
    uint64_t *private = malloc(sizeof *private);
    if (private) *private = mine;
    errno = 80 + (int)i;
    pthread_mutex_lock(&mutex);
    started++;
    pthread_cond_broadcast(&condition);
    while (!gate) pthread_cond_wait(&condition, &mutex);
    pthread_mutex_unlock(&mutex);
    for (int j = 0; j < LOOPS; ++j) {
        if (cookie != mine || uninitialized != i + 5 || errno != (int)(80 + i)) status = 45;
        if (!sentinel(mine + j)) status = 46;
        pthread_mutex_lock(&mutex);
        count++;
        pthread_mutex_unlock(&mutex);
        if (j % 20 == 0) pthread_barrier_wait(&barrier);
    }
    if (pthread_sigmask(SIG_SETMASK, NULL, &mask) ||
        sigismember(&mask, SIGUSR1) != (int)(i % 2) ||
        sigismember(&mask, SIGUSR2) != (int)(1 - i % 2)) status = 47;
    if (!private || *private != mine) status = 48;
    free(private);
    return (void *)(mine + 1);
}

static void *reused(void *id) {
    if (cookie != 0x1beca55e || uninitialized || errno) return NULL;
    cookie = (uintptr_t)id;
    uninitialized = cookie;
    if (!sentinel(cookie) || pthread_setspecific(key, (void *)&cookie)) return NULL;
    return id;
}

static void *park(void *arg) {
    parked = 1;
    if (syscall(SYS_futex, &value, FUTEX_WAIT_BITSET_PRIVATE, 0, NULL, NULL, 2)) return NULL;
    return arg;
}

static int requeue(void) {
    while (!parked) sched_yield();
    if (syscall(SYS_futex, &value, FUTEX_CMP_REQUEUE_PRIVATE, 0, 1, &destination, 1) != -1 ||
        errno != EAGAIN) return 0;
    for (;;) {
        long moved = syscall(SYS_futex, &value, FUTEX_CMP_REQUEUE_PRIVATE, 0, 1, &destination, 0);
        if (moved) return moved == 1;
        sched_yield();
    }
}

int main(int argc, char **argv) {
    if (cookie != 0x1beca55e || uninitialized) return 10;
    for (int i = 0; i < 256; ++i)
        if (!switch_byte((uint8_t)i) || !backward_switch((uint8_t)i)) return 35;
    cookie = 0xdeadbeef;
    pthread_t threads[N];
    void *result;
    if (argc == 2 && argv[1][0] == 't') {
        if (syscall(SYS_nanosleep, NULL, NULL) != -1 || errno != EFAULT) return 40;
        if (syscall(SYS_clock_nanosleep, CLOCK_MONOTONIC, 0, NULL, NULL) != -1 || errno != EFAULT) return 41;
        if (syscall(SYS_clock_getres, CLOCK_MONOTONIC, NULL)) return 42;
        struct timespec now, coarse;
        if (clock_gettime(CLOCK_REALTIME, &now) || clock_gettime(CLOCK_REALTIME_COARSE, &coarse) ||
            coarse.tv_sec < now.tv_sec - 1 || coarse.tv_sec > now.tv_sec + 1) return 43;
        if (clock_gettime(CLOCK_MONOTONIC, &now) || clock_gettime(CLOCK_MONOTONIC_COARSE, &coarse) ||
            coarse.tv_sec < now.tv_sec - 1 || coarse.tv_sec > now.tv_sec + 1) return 44;
        if (clock_getres(CLOCK_MONOTONIC_RAW, &now) || clock_gettime(CLOCK_MONOTONIC_RAW, &coarse)) return 45;
        if (syscall(SYS_clock_gettime, -1, &now) != -1 || errno != EINVAL) return 46;
        return 0;
    }
    if (argc == 2 && argv[1][0] == 'g') {
        if (pthread_create(threads, NULL, park, &value)) return 11;
        if (!requeue()) return 34;
        syscall(SYS_exit_group, 23);
        return 12;
    }
    if (pthread_barrier_init(&barrier, NULL, N) || pthread_key_create(&key, destroy)) return 13;
    for (uintptr_t i = 0; i < N; ++i)
        if (pthread_create(&threads[i], NULL, worker, (void *)i)) return 14;
    pthread_mutex_lock(&mutex);
    while (started < N) pthread_cond_wait(&condition, &mutex);
    gate = 1;
    pthread_cond_broadcast(&condition);
    pthread_mutex_unlock(&mutex);
    for (uintptr_t i = 0; i < N; ++i) {
        if (pthread_join(threads[i], &result) || (uintptr_t)result != 0x71230001 + i) return 15;
        if (observed[i] == (uintptr_t)&cookie) return 16;
        for (uintptr_t j = 0; j < i; ++j)
            if (tids[i] == tids[j] || observed[i] == observed[j]) return 17;
    }
    if (cookie != 0xdeadbeef || uninitialized) return 18;
    if (count != N * LOOPS || initialized != 1 || destroyed != N) return 19;
    if (status) return status;
    for (uintptr_t i = 1; i <= REUSE; ++i) {
        if (pthread_create(threads, NULL, reused, (void *)i)) return 20;
        if (pthread_join(*threads, &result) || (uintptr_t)result != i) return 21;
    }
    if (destroyed != N + REUSE || pthread_key_delete(key)) return 22;
    struct timespec delay = {0, 1000000};
    struct timespec invalid = {0, 1000000000}, past = {0};
    if (syscall(SYS_nanosleep, &delay, NULL) ||
        syscall(SYS_clock_nanosleep, CLOCK_REALTIME, TIMER_ABSTIME, &past, NULL) ||
        syscall(SYS_clock_nanosleep, CLOCK_REALTIME, 0, &delay, NULL)) return 38;
    struct timespec resolution = {0};
    if (syscall(SYS_nanosleep, &invalid, NULL) != -1 || errno != EINVAL ||
        syscall(SYS_clock_getres, CLOCK_MONOTONIC, &resolution) ||
        resolution.tv_sec || resolution.tv_nsec <= 0 || resolution.tv_nsec >= 1000000000) return 39;
    if (syscall(SYS_futex, &value, FUTEX_WAIT_PRIVATE, 1, NULL, NULL, 0) != -1 || errno != EAGAIN) return 24;
    if (syscall(SYS_futex, &value, FUTEX_WAIT_PRIVATE, 0, &delay, NULL, 0) != -1 || errno != ETIMEDOUT) return 25;
    struct timespec until;
    if (clock_gettime(CLOCK_MONOTONIC, &until)) return 26;
    until.tv_nsec += 1000000;
    if (until.tv_nsec >= 1000000000) {
        until.tv_nsec -= 1000000000;
        until.tv_sec++;
    }
    if (syscall(SYS_futex, &value, FUTEX_WAIT_BITSET_PRIVATE, 0, &until, NULL, 2) != -1 ||
        errno != ETIMEDOUT) return 27;
    if (syscall(SYS_futex, &value, FUTEX_WAKE_BITSET_PRIVATE, 1, NULL, NULL, 0) != -1 ||
        errno != EINVAL) return 28;
    if (pthread_create(threads, NULL, park, &value)) return 29;
    if (!requeue()) return 30;
    if (syscall(SYS_futex, &value, FUTEX_WAKE_PRIVATE, 1, 0, NULL, 0) ||
        syscall(SYS_futex, &destination, FUTEX_WAKE_BITSET_PRIVATE, 1, NULL, NULL, 1) ||
        syscall(SYS_futex, &destination, FUTEX_WAKE_BITSET_PRIVATE, 1, NULL, NULL, 2) != 1) return 31;
    if (pthread_join(*threads, &result) || result != &value) return 32;
    if (status) return status;
    enum { PAGE = 16384, M = 1 << 20, SIZE = 64 * M };
    unsigned char *pages = aligned_alloc(PAGE, SIZE);
    if (!pages) return 35;
    for (int i = 0; i < SIZE; i += 4096) pages[i] = 42;
    if (syscall(SYS_madvise, pages + M, SIZE - 2 * M, 4)) return 36;
    for (int i = 0; i < SIZE; i += 4096)
        if (pages[i] != (i < M || i >= SIZE - M ? 42 : 0)) return 37;
    free(pages);
    const char msg[] = "guest pass TLS, x18, SIMD, mutex, barrier, condvar, join, reuse, futex\n";
    return write(1, msg, sizeof msg - 1) == sizeof msg - 1 ? 0 : 33;
}
