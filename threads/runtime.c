#define _GNU_SOURCE
#include "runtime.h"
#include "../macos/address.h"
#if defined(LINXNU_DESKTOP_COMMANDS) && defined(SESSION)
#include "../macos/events.h"
#endif
#include <errno.h>
#include <limits.h>
#include <pthread.h>
#include <sched.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#ifdef __APPLE__
#include <mach/mach.h>
#include <mach/processor_info.h>
#include <stdlib.h>
#include <sys/sysctl.h>
#else
#include <sys/sysinfo.h>
#endif

typedef unsigned long word;
enum { PAGE = 16384, THREADS = 64, STACK_LIMIT = 32 << 20 };

static thread_range valid;
static thread_call forward_call;

static int inside(word p, word n, word base, word length) {
    return p >= base && n <= length && p - base <= length - n;
}

static word page_end(word bytes) {
    return (bytes + PAGE - 1) & ~(word)(PAGE - 1);
}

struct delivery {
    struct frame saved;
    word tls, shadow, number, extended;
};

_Static_assert(sizeof(struct delivery) == 816 && offsetof(struct delivery, number) == 800 &&
               offsetof(struct delivery, extended) == 808 &&
               sizeof(struct delivery) + offsetof(struct linux_child_info, context.mask) == 984, "signal delivery ABI");

struct thread {
    word tls, shadow, host_sp;
    word tid, clear, sigmask, low, high;
    struct frame frame;
    pthread_t pthread;
    int finished;
    int interrupt;
    word handler;
#if defined(LINXNU_DESKTOP_COMMANDS) && defined(SESSION)
    struct session_child_change child;
#endif
};

_Static_assert(offsetof(struct thread, shadow) == 8 && offsetof(struct thread, host_sp) == 16,
               "thread ABI");
_Static_assert(offsetof(struct thread, sigmask) == 40, "signal mask ABI");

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
static pthread_cond_t sleepers = PTHREAD_COND_INITIALIZER;
static struct thread children[THREADS];
static struct waiter *waiters;
static int active, legacy, exiting;
static long group_status;
static struct thread_stats counts;
static struct thread *leader;
static word sequence = 1ul << 28;
static word inherited_mask;
#if defined(LINXNU_CLIENT_EGL) || defined(LINXNU_SPAWN)
void thread_exec_mask(word *value, int restore) {
    if (restore) inherited_mask = *value;
    else *value = inherited_mask;
}
#endif

extern long enter_thread(struct thread *, word, const struct frame *) __asm__("_enter_thread");
long thread_service(struct frame *) __asm__("_thread_service");

#ifdef LINXNU_THREADS
long thread_interrupt_masked(int number, word handler, word mask) {
    if (!self || number < 1 || number > 64 || handler <= 1 || (handler & 3)) return -22;
    if (mask & (1ul << (number - 1))) return -11;
    self->interrupt = number;
    self->handler = handler;
    return -4;
}

long thread_interrupt_handler(int number, word handler) {
    return self ? thread_interrupt_masked(number, handler, self->sigmask) : -22;
}

struct poll_wait {
    struct poll_wait *next;
    struct pollfd *fds;
    nfds_t count;
    int signal;
};

struct stream_wait {
    struct stream_wait *next;
    pthread_t worker;
    pthread_cond_t finished;
    int original, fd, reading, done, error;
    unsigned char *bytes;
    size_t count;
    ssize_t result;
};

static struct poll_wait *polling;
static struct stream_wait *streams;

void thread_interrupt_io(int fd) {
    for (struct poll_wait *p = polling; p; p = p->next) {
        int notify = fd < 0;
        for (nfds_t i = 0; fd >= 0 && i < p->count; ++i) {
            if (p->fds[i].fd != fd) continue;
            p->fds[i].revents = POLLNVAL;
            notify = 1;
        }
        if (notify && p->signal >= 0) {
            unsigned char byte = 1;
            while (write(p->signal, &byte, 1) < 0 && errno == EINTR) {}
            p->signal = -1;
        }
    }
    for (struct stream_wait *s = streams; s; s = s->next)
        if (!s->done && (fd < 0 || fd == s->original)) pthread_cancel(s->worker);
}

int thread_poll(struct pollfd *fds, nfds_t count, int timeout) {
    if (!active || !timeout) return poll(fds, count, timeout);
    if (count > THREAD_POLL_LIMIT) {
        errno = EINVAL;
        return -1;
    }
    int wake[2];
    if (pipe(wake)) return -1;
    struct pollfd copy[THREAD_POLL_LIMIT + 1];
    for (nfds_t i = 0; i < count; ++i) {
        fds[i].revents = 0;
        copy[i] = fds[i];
    }
    copy[count] = (struct pollfd){wake[0], POLLIN, 0};
    struct poll_wait wait = {polling, fds, count, wake[1]};
    polling = &wait;
    pthread_mutex_unlock(&lock);
    int rc = poll(copy, count + 1, timeout);
    int error = errno;
    pthread_mutex_lock(&lock);
    struct poll_wait **p = &polling;
    while (*p != &wait) p = &(*p)->next;
    *p = wait.next;
    close(wake[0]);
    close(wake[1]);
    if (exiting || (rc < 0 && wait.signal >= 0)) {
        errno = exiting ? EINTR : error;
        return -1;
    }
    int ready = 0;
    for (nfds_t i = 0; i < count; ++i) {
        if (!fds[i].revents && rc > 0) fds[i].revents = copy[i].revents;
        if (fds[i].revents) ++ready;
    }
    return ready;
}

static void stream_finished(void *context) {
    struct stream_wait *s = context;
    pthread_mutex_lock(&lock);
    s->done = 1;
    pthread_cond_signal(&s->finished);
    pthread_mutex_unlock(&lock);
}

static void *stream_worker(void *context) {
    struct stream_wait *s = context;
    pthread_cleanup_push(stream_finished, s);
    s->result = s->reading ? read(s->fd, s->bytes, s->count) : write(s->fd, s->bytes, s->count);
    s->error = errno;
    pthread_cleanup_pop(1);
    return NULL;
}

ssize_t thread_stream(int fd, int reading, unsigned char *bytes, size_t count) {
    if (!active || !count) return reading ? read(fd, bytes, count) : write(fd, bytes, count);
    struct stream_wait s = {.next = streams, .original = fd, .fd = dup(fd), .reading = reading,
                            .bytes = bytes, .count = count};
    if (s.fd < 0) return -1;
    int error = pthread_cond_init(&s.finished, NULL);
    if (!error) {
        error = pthread_create(&s.worker, NULL, stream_worker, &s);
        if (!error) {
            streams = &s;
            while (!s.done) pthread_cond_wait(&s.finished, &lock);
            struct stream_wait **p = &streams;
            while (*p != &s) p = &(*p)->next;
            *p = s.next;
            void *status;
            error = pthread_join(s.worker, &status);
            if (!error && status == PTHREAD_CANCELED) error = exiting ? EINTR : EBADF;
        }
        pthread_cond_destroy(&s.finished);
    }
    close(s.fd);
    errno = error ? error : s.error;
    return error ? -1 : s.result;
}
#endif

static long wake(word address, int count, uint32_t bits) {
    int woken = 0;
    for (struct waiter *w = waiters; w && woken < count; w = w->next) {
        if (!w->ready && w->address == address && (bits & w->bits)) {
            w->ready = 1;
            pthread_cond_signal(&w->cond);
            ++woken;
        }
    }
    counts.wakes += woken;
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

static long sleep_until(const word *r) {
    int clocked = r[8] == 115;
    if (clocked && (r[0] > 1 || r[1] > 1)) return -22;
    int absolute = clocked && r[1];
    struct timespec until;
    int rc = get_deadline(r[clocked ? 2 : 0], absolute, &until);
    if (rc) return rc;
    while (!exiting && !rc) rc = timed_wait(&sleepers, &until, absolute && !r[0]);
    if (exiting) return -4;
    return rc == ETIMEDOUT ? 0 : -22;
}

static long read_clock(const word *r) {
    static const clockid_t clocks[] = {CLOCK_REALTIME, CLOCK_MONOTONIC, CLOCK_PROCESS_CPUTIME_ID,
                                       CLOCK_THREAD_CPUTIME_ID, CLOCK_MONOTONIC_RAW,
                                       CLOCK_REALTIME, CLOCK_MONOTONIC};
    if (r[0] >= sizeof clocks / sizeof *clocks) return -22;
    int resolution = r[8] == 114;
    if (resolution && !r[1]) return 0;
    if (!valid(r[1], 16, 1)) return -14;
    struct timespec ts;
    clockid_t id = clocks[r[0]];
    if (resolution ? clock_getres(id, &ts) : clock_gettime(id, &ts)) return -22;
    int64_t values[] = {ts.tv_sec, ts.tv_nsec};
    memcpy((void *)r[1], values, sizeof values);
    return 0;
}

#ifdef LINXNU_SPAWN
static int child_delay(pthread_cond_t *cond) {
    struct timespec until;
    if (clock_gettime(CLOCK_MONOTONIC, &until)) return EINVAL;
    until.tv_nsec += 4000000;
    if (until.tv_nsec >= 1000000000) {
        ++until.tv_sec;
        until.tv_nsec -= 1000000000;
    }
    int status = timed_wait(cond, &until, 0);
    return status == ETIMEDOUT ? 0 : status;
}

static long concurrent_wait(const word *r) {
    word args[9];
    memcpy(args, r, sizeof args);
    args[2] |= 1;
    while (!exiting) {
        long rc = forward_call(args);
        if (rc || (r[2] & 1)) return rc;
        if (child_delay(&sleepers)) return -4;
    }
    return -4;
}
#endif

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
        counts.moves += moved;
        return woken + moved;
    }
    if (command != 0 && command != 9) return -38;
    struct timespec until;
    if (r[3]) {
        int rc = get_deadline(r[3], command == 9, &until);
        if (rc) return rc;
    }
    if (__atomic_load_n((uint32_t *)addr, __ATOMIC_ACQUIRE) != (uint32_t)r[2]) {
        counts.races++;
        return -11;
    }
#if defined(LINXNU_DESKTOP_COMMANDS) && defined(SESSION)
    if (!active && !r[3] && (r[1] & 128) && session_child_change(self->sigmask, 1, &self->child))
        return thread_interrupt_handler(17, session_terminal_handler(17));
#endif
    struct waiter w = {.address = addr, .bits = bits};
    if (pthread_cond_init(&w.cond, NULL)) return -12;
    counts.waits++;
    struct waiter **slot = &waiters;
    while (*slot) slot = &(*slot)->next;
    *slot = &w;
    int rc = 0;
    while (!w.ready && !exiting && !rc) {
        if (r[3]) rc = timed_wait(&w.cond, &until, realtime);
#ifdef LINXNU_SPAWN
        else if ((r[1] & 128) && session_child_waiting(self->sigmask)) {
            if (session_child_change(self->sigmask, 0, &self->child)) {
                thread_interrupt_handler(17, session_terminal_handler(17));
                rc = EINTR;
            } else rc = child_delay(&w.cond);
        }
#endif
        else rc = pthread_cond_wait(&w.cond, &lock);
    }
    slot = &waiters;
    while (*slot != &w) slot = &(*slot)->next;
    *slot = w.next;
    pthread_cond_destroy(&w.cond);
    if (w.ready) return 0;
    if (rc == ETIMEDOUT) {
        counts.timeouts++;
        return -110;
    }
    return -4;
}

static void clear_tid(struct thread *t) {
    if (t->clear && valid(t->clear, 4, 1)) {
        __atomic_store_n((uint32_t *)t->clear, 0, __ATOMIC_RELEASE);
        wake(t->clear, 1, UINT32_MAX);
        counts.cleared++;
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
    if (r[1] <= ULONG_MAX - (PAGE - 1)) {
        word length = page_end(r[1]);
        if (r[0] <= ULONG_MAX - length && busy(r[0], r[0] + length)) return -16;
    }
    return forward_call(r);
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
#ifdef LINXNU_SPAWN
        if (a.flags == 0x100004100ul && a.signal == 17) return -38;
#endif
        if (!(a.flags & 0x10000)) return active || self != leader ? -11 : -38;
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
    if (sequence == (1ul << 30) - 1) return -11;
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
    if (r[8] == 435) ++counts.clone3s;
    else ++counts.clones;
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

static long affinity(const word *r) {
    if (!r[1] || r[1] % sizeof(word)) return -22;
    struct thread *target = NULL;
    int id = (int)r[0];
    if (!id || id == (int)self->tid) target = self;
    else if (id == (int)leader->tid) target = leader;
    else {
        for (int i = 0; i < THREADS; ++i)
            if (!children[i].finished && id == (int)children[i].tid) target = &children[i];
        if (!target) return -3;
    }
    word mask[16] = {0};
#ifdef __APPLE__
    long n = sysconf(_SC_NPROCESSORS_ONLN);
    if (n <= 0 || (word)n > sizeof mask * CHAR_BIT) return -22;
    for (long cpu = 0; cpu < n; ++cpu) mask[cpu / 64] |= 1ul << (cpu % 64);
#else
    cpu_set_t cpus;
    CPU_ZERO(&cpus);
    int error = pthread_getaffinity_np(target->pthread, sizeof cpus, &cpus);
    if (error) return error == ESRCH ? -3 : -22;
    _Static_assert(sizeof cpus <= sizeof mask, "CPU mask capacity");
    memcpy(mask, &cpus, sizeof cpus);
#endif
    word words = sizeof mask / sizeof *mask;
    while (words && !mask[words - 1]) --words;
    word bytes = words * sizeof(word);
    if (!bytes || r[1] < bytes) return -22;
    if (!valid(r[2], bytes, 1)) return -14;
    memcpy((void *)r[2], mask, bytes);
    return (long)bytes;
}

#ifdef __APPLE__
typedef struct {
    long uptime;
    word loads[3], totalram, freeram, sharedram, bufferram, totalswap, freeswap;
    uint16_t procs, padding[3];
    word totalhigh, freehigh;
    uint32_t mem_unit, reserved;
} guest_sysinfo;

static int host_sysinfo(guest_sysinfo *info) {
    struct timespec now;
    long page = sysconf(_SC_PAGESIZE);
    size_t size = sizeof info->totalram;
    if (page <= 0 || clock_gettime(CLOCK_MONOTONIC, &now) ||
        sysctlbyname("hw.memsize", &info->totalram, &size, NULL, 0) ||
        size != sizeof info->totalram || !info->totalram) return -1;
    mach_port_t host = mach_host_self();
    if (!MACH_PORT_VALID(host)) return -1;
    vm_statistics64_data_t vm = {0};
    mach_msg_type_number_t count = HOST_VM_INFO64_COUNT;
    kern_return_t status = host_statistics64(host, HOST_VM_INFO64, (host_info64_t)&vm, &count);
    mach_port_deallocate(mach_task_self(), host);
    if (status != KERN_SUCCESS || !count || vm.free_count > info->totalram / (word)page) return -1;
    info->uptime = now.tv_sec + (now.tv_nsec != 0);
    info->freeram = (word)vm.free_count * page;
    info->mem_unit = 1;
    info->procs = (uint16_t)(active + 1);
    struct xsw_usage swap;
    size = sizeof swap;
    if (!sysctlbyname("vm.swapusage", &swap, &size, NULL, 0) && size == sizeof swap) {
        info->totalswap = swap.xsu_total;
        info->freeswap = swap.xsu_avail;
    }
    double load[3];
    int samples = getloadavg(load, 3);
    for (int i = 0; i < samples; ++i) info->loads[i] = (word)(load[i] * 65536);
    return 0;
}
#else
typedef struct sysinfo guest_sysinfo;
static int host_sysinfo(guest_sysinfo *info) {
    return sysinfo(info);
}
#endif

_Static_assert(sizeof(guest_sysinfo) == 112 && offsetof(guest_sysinfo, totalram) == 32 &&
               offsetof(guest_sysinfo, freeram) == 40 && offsetof(guest_sysinfo, mem_unit) == 104,
               "AArch64 Linux sysinfo ABI");

#ifdef LINXNU_THREADS
int thread_resource_read(enum thread_resource file, char *buf, size_t size) {
    if (file != THREAD_MEMINFO && file != THREAD_UPTIME) return -1;
#ifdef __APPLE__
    if (file == THREAD_MEMINFO) {
        guest_sysinfo info = {0};
        if (host_sysinfo(&info)) return -1;
        int n = snprintf(buf, size, "MemTotal:       %8lu kB\nMemFree:        %8lu kB\n",
                         info.totalram / 1024, info.freeram / 1024);
        if (!info.totalswap || n < 0 || (size_t)n >= size) return n;
        int more = snprintf(buf + n, size - n, "SwapTotal:      %8lu kB\nSwapFree:       %8lu kB\n",
                            info.totalswap / 1024, info.freeswap / 1024);
        return more < 0 ? -1 : n + more;
    }
    struct timespec now;
    long ticks = sysconf(_SC_CLK_TCK);
    if (ticks <= 0 || clock_gettime(CLOCK_MONOTONIC, &now) || now.tv_sec >= UINT32_MAX / ticks)
        return -1;
    mach_port_t host = mach_host_self();
    if (!MACH_PORT_VALID(host)) return -1;
    natural_t cpus;
    processor_info_array_t values;
    mach_msg_type_number_t count;
    kern_return_t rc = host_processor_info(host, PROCESSOR_CPU_LOAD_INFO, &cpus, &values, &count);
    mach_port_deallocate(mach_task_self(), host);
    if (rc != KERN_SUCCESS) return -1;
    word idle = 0;
    int complete = cpus && cpus <= count / PROCESSOR_CPU_LOAD_INFO_COUNT;
    if (complete) {
        processor_cpu_load_info_t load = (processor_cpu_load_info_t)values;
        for (natural_t i = 0; i < cpus; ++i) idle += load[i].cpu_ticks[CPU_STATE_IDLE];
    }
    vm_deallocate(mach_task_self(), (vm_address_t)values, count * sizeof *values);
    if (!complete) return -1;
    return snprintf(buf, size, "%ld.%02ld %lu.%02lu\n", (long)now.tv_sec,
                    now.tv_nsec / 10000000, idle / ticks, idle % ticks * 100 / ticks);
#else
    FILE *stream = fopen(file == THREAD_MEMINFO ? "/proc/meminfo" : "/proc/uptime", "re");
    if (!stream) return -1;
    size_t n = fread(buf, 1, size, stream);
    int complete = n && n < size && feof(stream) && !ferror(stream);
    return fclose(stream) || !complete ? -1 : (int)n;
#endif
}
#endif

static long resource_info(word address) {
    guest_sysinfo info = {0};
    if (!valid(address, sizeof info, 1)) return -14;
    if (host_sysinfo(&info)) {
        memset((void *)address, 0, sizeof info);
        return -5;
    }
    memcpy((void *)address, &info, sizeof info);
    return 0;
}

static long syscall_locked(const word *r, const struct frame *frame) {
    switch (r[8]) {
    case 93: return (long)(r[0] & 255);
    case 94:
        exiting = 1;
#ifdef LINXNU_THREADS
        thread_interrupt_io(-1);
#endif
        group_status = (long)(r[0] & 255);
        pthread_cond_broadcast(&sleepers);
        for (struct waiter *w = waiters; w; w = w->next) pthread_cond_signal(&w->cond);
        return group_status;
    case 96:
        if (r[0] && (!valid(r[0], 4, 1) || r[0] & 3)) return -14;
        self->clear = r[0];
        return (long)self->tid;
    case 98: return futex(r);
    case 101: case 115: return sleep_until(r);
    case 113: case 114: return read_clock(r);
    case 123: return affinity(r);
    case 135: return signal_mask(r);
    case 172: return getpid();
    case 178: return (long)self->tid;
    case 179: return resource_info(r[0]);
    case 215: case 216: case 226: case 233: return change_memory(r);
    case 220: case 435: return clone_thread(r, frame);
#ifdef LINXNU_SPAWN
    case 260: return active ? concurrent_wait(r) : forward_call(r);
#endif
    default: return forward_call(r);
    }
}

int thread_concurrent(void) {
    return active != 0;
}

#ifdef BUNDLE
word thread_call_site(const word *request) {
    if (!self || self->host_sp < sizeof(struct frame)) return 0;
    const struct frame *frame = (const struct frame *)(self->host_sp - sizeof *frame);
    return request == frame->x ? frame->saved[11] : 0;
}
#endif

static int reap(void) {
    for (int i = 0; i < THREADS; ++i) {
        if (!children[i].tid) continue;
        if (!children[i].finished || pthread_join(children[i].pthread, NULL)) return -1;
        children[i] = (struct thread){0};
    }
    return 0;
}

#if defined(BUNDLE) && defined(SESSION) && defined(LINXNU_DESKTOP_COMMANDS)
static long spawn_call(struct frame *frame, word *args) {
    enum { CLONE_ARGS = 56, SPAWN_ARGS = 144, CLONE3_USED = 68, SPAWN_ERROR = 72, END = SPAWN_ARGS + 80 };
    _Static_assert(CLONE_ARGS + sizeof(struct clone_args) == SPAWN_ARGS, "glibc spawn frame");
    word sp = frame->sp, top = args[1];
    if ((sp | top) & 15 || sp > ULONG_MAX - END || frame->x[12] != sp + SPAWN_ARGS ||
        !valid(sp, END, 0) || !valid(sp, END, 1)) return -38;
    word caller;
    memcpy(&caller, (const void *)sp, sizeof caller);
    if (!session_glibc_spawn(caller, frame->x[10])) return -38;
    struct clone_args a;
    memcpy(&a, (const void *)(sp + CLONE_ARGS), sizeof a);
    if (a.flags != 0x100004100ul || a.signal != 17 || a.pidfd || a.ctid || a.ptid || a.tls ||
        a.set_tid || a.set_tid_size || a.cgroup || args[2] || args[3] || args[4] ||
        a.stack % PAGE || a.size < PAGE || a.size > STACK_LIMIT || a.stack >= top ||
        top - a.stack != a.size || (a.stack < sp + END && top > sp) || !memory_valid(a.stack, a.size, 1))
        return -38;
    unsigned char used;
    int error;
    memcpy(&used, (const void *)(sp + SPAWN_ARGS + CLONE3_USED), sizeof used);
    memcpy(&error, (const void *)(sp + SPAWN_ARGS + SPAWN_ERROR), sizeof error);
    if (used || error) return -38;
#ifdef LINXNU_SPAWN
    if (active || self != leader) return session_spawn_parallel(sp + SPAWN_ARGS);
#endif
    args[1] = 0;
    long rc = session_spawn(args, sp + SPAWN_ARGS + SPAWN_ERROR);
    if (!rc) {
        frame->sp = top - 16;
        memcpy((void *)frame->sp, (const void *)sp, 16);
    }
    return rc;
}
#endif

static long process_call(struct frame *frame) {
    word args[9];
    memcpy(args, frame->x, sizeof args);
    long rc;
    if (args[8] == 220 && args[1]) {
        if (args[0] != 0x4111) return -38;
        if (frame->sp <= ULONG_MAX - 16 && args[1] == frame->sp + 16) {
            args[1] = 0;
            rc = forward_call(args);
        }
#if defined(BUNDLE) && defined(SESSION) && defined(LINXNU_DESKTOP_COMMANDS)
        else rc = spawn_call(frame, args);
#else
        else return -38;
#endif
    } else rc = forward_call(args);
    if (args[8] == 220 && !rc) {
        self->tid = (word)getpid();
        self->pthread = pthread_self();
        self->clear = args[0] & 0x200000 ? args[4] : 0;
    }
    if (args[8] == 221 && rc == LONG_MIN) frame->x[8] = 93;
    return rc;
}

long thread_service(struct frame *frame) {
    pthread_mutex_lock(&lock);
    word *r = frame->x;
    if (!exiting && (r[8] == 221 || (r[8] == 220 && !(r[0] & 0x10000)))) {
#ifdef LINXNU_SPAWN
        if ((active || self != leader) && r[8] == 220 && r[0] == 0x4111 && r[1]) {
            word args[9];
            memcpy(args, r, sizeof args);
            long result = spawn_call(frame, args);
            pthread_mutex_unlock(&lock);
            return result;
        }
#endif
        int denied = active || self != leader || reap();
        pthread_mutex_unlock(&lock);
        if (denied) return r[8] == 220 ? -11 : -16;
        return process_call(frame);
    }
    if (!exiting && r[8] == 124) {
        pthread_mutex_unlock(&lock);
        return sched_yield() ? -5 : 0;
    }
    long rc = exiting ? group_status : syscall_locked(r, frame);
    size_t bytes = sizeof(struct delivery);
#if defined(LINXNU_DESKTOP_COMMANDS) && defined(SESSION)
    if (!exiting && !self->interrupt && r[8] != 133) {
        int number = session_terminal_pending(self->sigmask, r[8]);
        if (number) thread_interrupt_handler(number, session_terminal_handler(number));
    }
    if (!exiting && r[8] != 93 && (!self->interrupt || self->interrupt == 17) && session_child_details()) {
        int suspended = r[8] == 133 && rc > 1;
        if (self->child.pid || ((r[8] != 133 || suspended) &&
            session_child_change(suspended ? 0 : self->sigmask, 0, &self->child))) {
            if (!self->interrupt && !suspended) thread_interrupt_handler(17, session_terminal_handler(17));
            bytes += sizeof(struct linux_child_info);
        } else if (suspended || self->interrupt == 17) {
            self->interrupt = 0;
            self->handler = 0;
            rc = -4;
        }
    }
#endif
    if (exiting) {
        r[8] = 93;
        rc = group_status;
    } else if ((r[8] == 133 && rc > 1) || self->interrupt) {
        word copy = frame->sp - bytes;
        if (frame->sp < bytes || (copy & 15) || !valid(copy, bytes, 1)) rc = -14;
        else {
            struct delivery *delivery = (void *)copy;
            *delivery = (struct delivery){*frame, self->tls, self->shadow, self->interrupt ? (word)self->interrupt : 17,
                                          bytes > sizeof *delivery};
            delivery->saved.x[0] = self->interrupt ? (word)rc : (word)-4;
            r[1] = copy;
            if (self->interrupt) {
                r[8] = 133;
                rc = (long)self->handler;
            }
#if defined(LINXNU_DESKTOP_COMMANDS) && defined(SESSION)
            if (delivery->extended) {
                const struct session_child_change *c = &self->child;
                if (!linux_child_prepare((void *)(delivery + 1), c->pid, desktop_user_id(), c->code,
                                         c->status, self->sigmask, &delivery->saved, self->shadow)) rc = -22;
                else self->sigmask |= c->block & ~((1ul << 8) | (1ul << 18));
            }
#endif
        }
#if defined(LINXNU_DESKTOP_COMMANDS) && defined(SESSION)
        self->child = (struct session_child_change){0};
#endif
        self->interrupt = 0;
        self->handler = 0;
    }
    pthread_mutex_unlock(&lock);
    return rc;
}

long thread_run(word *sp, thread_range check, thread_call service, int old, struct thread_stats *stats) {
    if (!sp || !check || !service || active || leader || waiters) return 125;
    valid = check;
    forward_call = service;
    counts = (struct thread_stats){0};
    exiting = 0;
    legacy = old;
    struct thread main_context = {.tid = (word)getpid(), .sigmask = inherited_mask, .pthread = pthread_self()};
    self = leader = &main_context;
    long rc = enter_thread(self, (word)sp, NULL);
    pthread_mutex_lock(&lock);
    if (rc != LONG_MIN) clear_tid(self);
    while (active) pthread_cond_wait(&drained, &lock);
    if (exiting) rc = group_status;
    inherited_mask = rc == LONG_MIN ? self->sigmask : 0;
    pthread_mutex_unlock(&lock);
    if (reap() || waiters) return 125;
    if (stats) *stats = counts;
    self = leader = NULL;
    return rc;
}
