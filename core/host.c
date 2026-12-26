// SPDX-License-Identifier: GPL-2.0-only
// Bounded, single-shot host for an in-kernel LKL experiment. No devices.
#include "host.h"
#include <asm/host_ops.h>
#define THREADS 128
#define STACK (64ul << 10)
struct context { word r[13]; };
struct lkl_sem { int count; };
struct lkl_mutex { unsigned owner, depth, recursive; };
struct fiber {
    struct context ctx;
    void (*fn)(void *);
    void *arg;
    struct lkl_sem *wait;
    unsigned done;
    word *guard;
};
extern void fiber_switch(struct context *, struct context *);
extern void jump_set(struct lkl_jmp_buf *, void (*)(void));
extern void jump_back(struct lkl_jmp_buf *, int);
extern long lkl_sys_halt(void);

static struct fiber fibers[THREADS];
static unsigned current, used;
static word next, limit, switches;
static struct { void (*fn)(void); word when; } timer;
static struct lkl_sem tick;

void puts_host(const char *s) {
    int n = 0;
    while (s[n]) ++n;
    console(s, n);
}
void hex(word n) {
    char out[16];
    for (int i=15; i>=0; --i, n>>=4) out[i]="0123456789abcdef"[n&15];
    console(out, 16);
}
static void *reserve(word n, word align) {
    word p = (next + align - 1) & -align;
    if (p < next || p > limit || n > limit - p) fail("arena exhausted");
    next = p+n;
    return (void *)p;
}
static void *alloc(word n) { return reserve(n,16); }
static void *pages(word n) { return reserve(n,16384); }
// The host owns the full arena until shutdown. No individual recycling.
static void release(void *p) { (void)p; }
static void page_free(void *p, word n) { (void)p; (void)n; }

static void schedule_host(void) {
    unsigned prev = current;
    struct fiber *old = &fibers[prev];
    if (old->guard && *old->guard != 0xabcddcba) fail("stack overflow");
    for (;;) {
        if (timer.when && clock_ns() >= timer.when) {
            timer.when = 0;
            tick.count++;
        }
        for (unsigned i = 1; i <= used; ++i) {
            unsigned id = (prev + i) % used;
            struct fiber *f = &fibers[id];
            if (f->done || (f->wait && !f->wait->count)) continue;
            if (id != prev) {
                current = id;
                ++switches;
                fiber_switch(&old->ctx, &f->ctx);
            }
            return;
        }
        if (!timer.when) fail("no runnable fibers");
    }
}
static struct lkl_sem *sem_new(int n) {
    struct lkl_sem *s = alloc(sizeof(*s));
    s->count=n;
    return s;
}
static void sem_free(struct lkl_sem *s) { release(s); }
static void up(struct lkl_sem *s) { ++s->count; }
static void down(struct lkl_sem *s) {
    fibers[current].wait = s;
    while (!s->count) schedule_host();
    fibers[current].wait = 0;
    --s->count;
}
static struct lkl_mutex *mutex_new(int r) {
    struct lkl_mutex *m = alloc(sizeof(*m));
    *m = (struct lkl_mutex){.recursive=r};
    return m;
}
static void mutex_free(struct lkl_mutex *m) { release(m); }
static void lock(struct lkl_mutex *m) {
    // No fiber may yield in an LKL host mutex critical section.
    if (m->depth && (m->owner != current || !m->recursive)) fail("lock contention");
    m->owner=current;
    ++m->depth;
}
static void unlock(struct lkl_mutex *m) {
    if (!m->depth || m->owner != current) fail("bad unlock");
    --m->depth;
}
static word self(void) { return current+1; }
static int equal(word a, word b) { return a==b; }
static void terminate(void) {
    fibers[current].done=1;
    schedule_host();
    fail("resumed dead thread");
}
static void entry(void) {
    struct fiber *f = &fibers[current];
    f->fn(f->arg);
    terminate();
}
static word spawn(void (*fn)(void *), void *arg) {
    if (used==THREADS) fail("thread limit");
    struct fiber *f = &fibers[used++];
    f->fn=fn;
    f->arg=arg;
    f->guard=alloc(STACK);
    *f->guard=0xabcddcba;
    f->ctx.r[11]=(word)entry;
    f->ctx.r[12]=(word)f->guard+STACK;
    return used;
}
static int join(word id) {
    if (!id || id>used || id==self()) return -1;
    while (!fibers[id-1].done) schedule_host();
    return 0;
}
static void timer_worker(void *arg) {
    (void)arg;
    for (;;) {
        down(&tick);
        if (timer.fn) timer.fn();
    }
}
static void *arm(void (*fn)(void)) { timer.fn=fn; return &timer; }
static int set_timer(void *p, word delta) {
    if (p!=&timer || !timer.fn) return -1;
    word now = clock_ns();
    timer.when = delta > ~0ul-now ? ~0ul : now+delta;
    return 0;
}
static void disarm(void *p) {
    (void)p;
    timer.fn=0;
    timer.when=0;
    tick.count=0;
}
static void panic_host(void) { fail("Linux panic"); }
static struct lkl_host_operations ops = {
    .print=console, .panic=panic_host,
    .sem_alloc=sem_new, .sem_free=sem_free, .sem_up=up, .sem_down=down,
    .mutex_alloc=mutex_new, .mutex_free=mutex_free, .mutex_lock=lock, .mutex_unlock=unlock,
    .thread_create=spawn, .thread_exit=terminate, .thread_join=join,
    .thread_self=self, .thread_equal=equal,
    .mem_alloc=alloc, .mem_free=release, .page_alloc=pages, .page_free=page_free,
    .time=clock_ns, .timer_alloc=arm, .timer_set_oneshot=set_timer, .timer_free=disarm,
    .jmp_buf_set=jump_set, .jmp_buf_longjmp=jump_back
};
word switch_count(void) { return switches; }
static void start(void *arena, word bytes, const char *options) {
    if (used || !arena || bytes > ~0ul-(word)arena) fail("invalid arena");
    next=(word)arena;
    limit=next+bytes;
    used=1;
    spawn(timer_worker,0);
    if (lkl_init(&ops) || lkl_start_kernel(options) || !lkl_is_running())
        fail("Linux startup");
}
void linux_start(void *arena, word bytes) {
    start(arena,bytes,"mem=64M loglevel=6");
}
void linux_start_hosted(void *arena, word bytes) {
    start(arena,bytes,"mem=64M loglevel=6 nohz=off");
}
long linux_syscall(long nr, long *args) {
    enum { FCHDIR=50, FSTATAT=79, FSTAT=80, UMASK=166, GETPID=172, STATX=291 };
    switch (nr) {
    case FCHDIR: case FSTATAT: case FSTAT: case UMASK: case GETPID: case STATX: break;
    default:
        if (timer.when && clock_ns() >= timer.when) schedule_host();
    }
    return lkl_syscall(nr,args);
}
void linux_stop(void) {
    if (lkl_sys_halt() || lkl_is_running()) fail("Linux halt");
    lkl_cleanup();
}

// Error paths only. Print the literal diagnostic, never interpret varargs.
void lkl_bug(const char *fmt, ...) { fail(fmt); }
int lkl_printf(const char *fmt, ...) { puts_host(fmt); return 0; }
void *memset(void *p, int c, word n) {
    unsigned char *d=p;
    while (n--) *d++=(unsigned char)c;
    return p;
}
