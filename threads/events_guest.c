#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <sys/mman.h>
#include <sys/signalfd.h>
#include <sys/syscall.h>
#include <sys/timerfd.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>

#include "events_wire.h"
#include "events_local.h"
#include "events_peer.h"

static _Thread_local volatile uint64_t cookie = 0x1beca55e;
static atomic_int parked;
static int channel, queue;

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

static int check_counter(void) {
    int count = eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK);
    int inner = epoll_create1(EPOLL_CLOEXEC), outer = epoll_create1(EPOLL_CLOEXEC);
    if (count < 0 || inner < 0 || outer < 0) return 10;
    uint64_t n = 0;
    if (read(count, &n, 8) != -1 || errno != EAGAIN || fcntl(count, F_GETFD) != FD_CLOEXEC) return 11;
    int alias = fcntl(count, F_DUPFD_CLOEXEC, 0);
    if (alias < 0 || alias == count || fcntl(alias, F_GETFD) != FD_CLOEXEC) return 12;
    struct epoll_event watch = {.events = EPOLLIN | EPOLLONESHOT,
                                .data.u64 = UINT64_C(0xa1b2c3d4c5d6e7f8)};
    struct epoll_event out[4];
    if (epoll_ctl(inner, EPOLL_CTL_ADD, count, &watch) ||
        epoll_ctl(inner, EPOLL_CTL_ADD, count, &watch) != -1 || errno != EEXIST) return 13;
    struct epoll_event nested = {.events = EPOLLIN, .data.u64 = 0x1234};
    if (epoll_ctl(outer, EPOLL_CTL_ADD, inner, &nested) ||
        epoll_ctl(inner, EPOLL_CTL_ADD, outer, &nested) != -1 || errno != ELOOP) return 14;
    if (epoll_pwait(outer, out, 4, 0, NULL) || eventfd_write(alias, 8) ||
        epoll_pwait(outer, out, 4, 500, NULL) != 1 || out[0].data.u64 != nested.data.u64 ||
        out[0].events != EPOLLIN) return 15;
    if (epoll_wait(inner, out, 4, 0) != 1 || out[0].data.u64 != watch.data.u64 ||
        out[0].events != EPOLLIN || epoll_wait(outer, out, 4, 0) || epoll_wait(inner, out, 4, 0))
        return 16;
    watch.events = EPOLLIN | EPOLLET;
    if (epoll_ctl(inner, EPOLL_CTL_MOD, count, &watch) || epoll_wait(inner, out, 4, 0) != 1 ||
        epoll_wait(inner, out, 4, 0) || epoll_wait(inner, out, 4, 0)) return 17;
    if (eventfd_read(alias, &n) || n != 8 || eventfd_write(count, 18) ||
        epoll_wait(inner, out, 4, 0) != 1 || eventfd_read(count, &n) || n != 18) return 18;
    if (eventfd_write(count, UINT64_MAX) != -1 || errno != EINVAL ||
        eventfd_write(count, UINT64_MAX - 1) || eventfd_write(count, 1) != -1 || errno != EAGAIN ||
        eventfd_read(alias, &n) || n != UINT64_MAX - 1) return 19;
    if (close(count) || eventfd_write(alias, 1) || epoll_wait(inner, out, 4, 0) != 1 ||
        close(alias) || epoll_wait(inner, out, 4, 0)) return 20;
    count = eventfd(2, EFD_SEMAPHORE | EFD_NONBLOCK);
    if (count < 0 || eventfd_read(count, &n) || n != 1 || eventfd_read(count, &n) || n != 1 ||
        eventfd_read(count, &n) != -1 || errno != EAGAIN) return 21;
    if (close(count) || close(inner) || close(outer)) return 22;
    return 0;
}

static int check_timer(void) {
    int timer = timerfd_create(CLOCK_MONOTONIC, TFD_CLOEXEC | TFD_NONBLOCK);
    int ep = epoll_create1(EPOLL_CLOEXEC);
    struct epoll_event watch = {.events = EPOLLIN | EPOLLONESHOT, .data.u64 = 767676};
    struct epoll_event out[4];
    struct itimerspec spec = {{0, 2000000}, {0, 3000000}}, previous;
    if (timer < 0 || ep < 0 || epoll_ctl(ep, EPOLL_CTL_ADD, timer, &watch) ||
        timerfd_settime(timer, 0, &spec, &previous) || previous.it_value.tv_sec ||
        previous.it_value.tv_nsec || timerfd_gettime(timer, &previous) ||
        previous.it_interval.tv_nsec != 2000000) return 23;
    uint64_t n = 0;
    if (epoll_pwait(ep, out, 4, 1000, NULL) != 1 || out[0].data.u64 != watch.data.u64 ||
        read(timer, &n, 8) != 8 || !n) return 24;
    if (clock_gettime(CLOCK_MONOTONIC, &spec.it_value)) return 25;
    spec.it_interval = (struct timespec){0};
    if (timerfd_settime(timer, TFD_TIMER_ABSTIME, &spec, NULL) ||
        epoll_ctl(ep, EPOLL_CTL_MOD, timer, &watch) || epoll_wait(ep, out, 4, 10) != 1 ||
        read(timer, &n, 8) != 8 || n != 1) return 26;
    spec.it_value = (struct timespec){0};
    if (timerfd_settime(timer, 0, &spec, NULL) || read(timer, &n, 8) != -1 || errno != EAGAIN)
        return 27;
    spec.it_value.tv_nsec = 1000000000;
    if (timerfd_settime(timer, 0, &spec, NULL) != -1 || errno != EINVAL ||
        close(timer) || close(ep)) return 28;
    return 0;
}

static int check_signals(void) {
    sigset_t set, old;
    sigemptyset(&set);
    sigaddset(&set, SIGUSR1);
    if (pthread_sigmask(SIG_BLOCK, &set, &old)) return 29;
    int fd = signalfd(-1, &set, SFD_NONBLOCK | SFD_CLOEXEC);
    if (fd < 0 || kill(getpid(), SIGUSR1)) return 30;
    struct pollfd wait[] = {{fd, POLLIN, 0}, {-1, POLLIN, 0}};
    struct timespec timeout = {0, 200000000};
    if (ppoll(wait, 2, &timeout, NULL) != 1 || wait[0].revents != POLLIN || wait[1].revents)
        return 31;
    struct signalfd_siginfo info;
    if (read(fd, &info, sizeof info) != sizeof info || info.ssi_signo != SIGUSR1 ||
        info.ssi_pid != (uint32_t)getpid() || read(fd, &info, sizeof info) != -1 ||
        errno != EAGAIN) return 32;
    if (close(fd) || pthread_sigmask(SIG_SETMASK, &old, NULL)) return 33;
    return 0;
}

static int check_pipe(void) {
    int pipefd[2];
    if (pipe2(pipefd, O_CLOEXEC | O_NONBLOCK)) return 34;
    char buf[8] = {0};
    struct iovec from[] = {{"abc", 3}, {"def", 3}};
    struct iovec to[] = {{buf, 2}, {buf + 2, 6}};
    struct pollfd waits[] = {{pipefd[0], POLLIN, 0}, {pipefd[1], POLLOUT, 0}};
    if (poll(waits, 2, 0) != 1 || waits[0].revents || waits[1].revents != POLLOUT) return 35;
    if (writev(pipefd[1], from, 2) != 6 || poll(waits, 2, 0) != 2 ||
        readv(pipefd[0], to, 2) != 6 || memcmp(buf, "abcdef", 6)) return 36;
    if (read(pipefd[0], buf, 8) != -1 || errno != EAGAIN ||
        close(pipefd[1]) || read(pipefd[0], buf, 8) || close(pipefd[0])) return 37;
    return 0;
}

static void *producer(void *arg) {
    (void)arg;
    if (cookie != 0x1beca55e || !sentinel(0x12345678)) return (void *)1;
    struct epoll_event event = {.events = EPOLLIN | EPOLLONESHOT, .data.u64 = 4242};
    if (epoll_ctl(queue, EPOLL_CTL_ADD, channel, &event)) return (void *)2;
    return (void *)(uintptr_t)eventfd_write(channel, 777);
}

static void *blocked(void *arg) {
    parked++;
    if ((uintptr_t)arg % 2) {
        struct epoll_event event;
        epoll_wait(queue, &event, 1, -1);
    } else {
        uint64_t n;
        eventfd_read(channel, &n);
    }
    _exit(42);
}

static int check_threads(int group) {
    channel = eventfd(0, EFD_CLOEXEC);
    queue = epoll_create1(EPOLL_CLOEXEC);
    if (channel < 0 || queue < 0) return 38;
    pthread_t threads[8];
    if (pthread_create(&threads[0], NULL, producer, NULL)) return 39;
    void *status;
    struct epoll_event out;
    uint64_t n = 0;
    int rc = epoll_wait(queue, &out, 1, 3000);
    if (rc < 0) return 100 + errno;
    if (rc && out.data.u64 != 4242) return 46;
    if (rc && eventfd_read(channel, &n)) return 47;
    if (rc && n != 777) return 48;
    if (pthread_join(threads[0], &status)) return 49;
    if (status) return 50 + (int)(uintptr_t)status;
    if (!rc) return 40;
    if (group) {
        for (int i = 0; i < 8; ++i)
            if (pthread_create(&threads[i], NULL, blocked, (void *)(uintptr_t)i)) return 41;
        while (parked < 8) sched_yield();
        struct timespec pause = {0, 3000000};
        ppoll(NULL, 0, &pause, NULL);
        _exit(0);
    }
    if (close(queue) || close(channel)) return 43;
    return 0;
}

static int check_modules(void) {
    for (int i = 0; i < 4; ++i) {
        void *handle = dlopen("libm.so.6", RTLD_NOW | RTLD_LOCAL);
        if (!handle || dlopen("libm.so.6", RTLD_NOW | RTLD_NOLOAD) != handle) return 50;
        double (*cosine)(double) = dlsym(handle, "cos");
        int *state = dlsym(handle, "signgam");
        if (!cosine || cosine(0.0) != 1.0 || !state || *state) return 51;
        *state = 11;
        if (dlclose(handle) || *state != 11 || dlclose(handle)) return 52;
        if (dlopen("libm.so.6", RTLD_NOW | RTLD_NOLOAD)) return 53;
    }
    return 0;
}

int main(int argc, char **argv) {
    if (!sentinel(cookie)) return 44;
    if (argc > 1 && !strcmp(argv[1], "display")) {
        int rc = check_display();
        return rc ? rc : check_peer();
    }
    if (argc > 1 && !strcmp(argv[1], "listener")) return check_listener();
    int rc = check_counter();
    if (!rc) rc = check_timer();
    if (!rc) rc = check_signals();
    if (!rc) rc = check_pipe();
    if (!rc) rc = check_modules();
    if (!rc) rc = check_threads(argc > 1 && !strcmp(argv[1], "group"));
    if (!rc && write(1, "events ok\n", 10) != 10) return 45;
    return rc;
}
