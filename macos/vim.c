#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <time.h>

static pthread_mutex_t lifecycle = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t wake = PTHREAD_COND_INITIALIZER;
static pthread_t worker;
static struct timespec deadline;
static int cancelled;
static atomic_int active;
static _Alignas(4) volatile int expired;

_Static_assert(sizeof(int) == 4 && ATOMIC_INT_LOCK_FREE == 2, "Vim timeout flag ABI");

static int set_deadline(long msec) {
    struct timespec now;
    if (msec <= 0 || clock_gettime(CLOCK_MONOTONIC, &now) || now.tv_sec < 0 ||
        now.tv_sec > (INT64_MAX - now.tv_nsec) / 1000000000) return 0;
    int64_t ns = (int64_t)now.tv_sec * 1000000000 + now.tv_nsec;
    if (msec > (INT64_MAX - ns) / 1000000) return 0;
    ns += (int64_t)msec * 1000000;
    deadline = (struct timespec){ns / 1000000000, ns % 1000000000};
    return 1;
}

static int wait_until_deadline(void) {
#ifdef __APPLE__
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return EINVAL;
    struct timespec left = {deadline.tv_sec - now.tv_sec, deadline.tv_nsec - now.tv_nsec};
    if (left.tv_nsec < 0) {
        left.tv_sec--;
        left.tv_nsec += 1000000000;
    }
    if (left.tv_sec < 0) return ETIMEDOUT;
    return pthread_cond_timedwait_relative_np(&wake, &lock, &left);
#else
    return pthread_cond_clockwait(&wake, &lock, CLOCK_MONOTONIC, &deadline);
#endif
}

static void *expire(void *unused) {
    (void)unused;
    pthread_mutex_lock(&lock);
    while (!cancelled) {
        int result = wait_until_deadline();
        if (!result || result == EINTR) continue;
        if (result == ETIMEDOUT && !cancelled) __atomic_store_n(&expired, 1, __ATOMIC_RELEASE);
        break;
    }
    pthread_mutex_unlock(&lock);
    return NULL;
}

static void disarm(void) {
    if (active) {
        pthread_mutex_lock(&lock);
        cancelled = 1;
        pthread_cond_signal(&wake);
        pthread_mutex_unlock(&lock);
        if (!pthread_join(worker, NULL)) active = 0;
    }
    __atomic_store_n(&expired, 0, __ATOMIC_RELEASE);
}

volatile int *lx_vim_start_timeout(long msec) {
    pthread_mutex_lock(&lifecycle);
    disarm();
    if (!active && set_deadline(msec)) {
        cancelled = 0;
        active = 1;
        if (pthread_create(&worker, NULL, expire, NULL)) active = 0;
    }
    pthread_mutex_unlock(&lifecycle);
    return &expired;
}

void lx_vim_stop_timeout(void) {
    pthread_mutex_lock(&lifecycle);
    disarm();
    pthread_mutex_unlock(&lifecycle);
}

void lx_vim_delete_timer(void) {
    lx_vim_stop_timeout();
}

int lx_vim_timer_active(void) {
    return atomic_load(&active);
}

#ifdef __linux__
extern __typeof__(lx_vim_start_timeout) _lx_vim_start_timeout __attribute__((alias("lx_vim_start_timeout")));
extern __typeof__(lx_vim_stop_timeout) _lx_vim_stop_timeout __attribute__((alias("lx_vim_stop_timeout")));
extern __typeof__(lx_vim_delete_timer) _lx_vim_delete_timer __attribute__((alias("lx_vim_delete_timer")));
#endif
