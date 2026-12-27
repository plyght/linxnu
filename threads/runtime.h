#pragma once
#include <stddef.h>
#include <string.h>

typedef int (*thread_range)(unsigned long, unsigned long, int);
typedef long (*thread_call)(const unsigned long *);

struct thread_stats {
    unsigned long waits, wakes, moves, timeouts, races, clones, clone3s, cleared;
};

struct frame {
    unsigned long x[18], saved[12], nzcv, fpcr, fpsr, sp;
    _Alignas(16) unsigned char vectors[512];
};

_Static_assert(offsetof(struct frame, sp) == 264 && sizeof(struct frame) == 784, "guest ABI");

struct linux_child_info {
    struct {
        int signo, error, code, padding, pid;
        unsigned uid;
        int status;
        unsigned char reserved[100];
    } info;
    struct {
        unsigned long flags, link, stack;
        unsigned stack_flags, padding;
        unsigned long stack_size, mask[16];
        _Alignas(16) unsigned long fault_address;
        unsigned long regs[31], sp, pc, pstate;
        _Alignas(16) unsigned magic;
        unsigned size, fpsr, fpcr;
        unsigned char vectors[512], reserved[4096 - 528];
    } context;
};

_Static_assert(offsetof(struct linux_child_info, context) == 128 &&
               offsetof(struct linux_child_info, context.fault_address) == 128 + 176 &&
               offsetof(struct linux_child_info, context.magic) == 128 + 176 + 288 &&
               sizeof(struct linux_child_info) == 128 + 4560, "Linux ARM64 child signal ABI");

static inline int linux_child_prepare(struct linux_child_info *out, int pid, unsigned uid, int code, int status,
                                      unsigned long mask, const struct frame *frame, unsigned long shadow) {
    if (!out || !frame || pid <= 0 || code < 1 || code > 6 ||
        (code == 1 ? (unsigned)status > 255 : status < 1 || status > 64)) return 0;
    memset(out, 0, sizeof *out);
    out->info.signo = 17;
    out->info.pid = pid;
    out->info.uid = uid;
    out->info.code = code;
    out->info.status = status;
    out->context.stack_flags = 2;
    out->context.mask[0] = mask;
    memcpy(out->context.regs, frame->x, sizeof frame->x);
    out->context.regs[18] = shadow;
    memcpy(out->context.regs + 19, frame->saved, sizeof frame->saved);
    out->context.sp = frame->sp;
    out->context.pc = frame->saved[11];
    out->context.pstate = frame->nzcv & 0xf0000000ul;
    out->context.magic = 0x46508001;
    out->context.size = 528;
    out->context.fpsr = (unsigned)frame->fpsr;
    out->context.fpcr = (unsigned)frame->fpcr;
    memcpy(out->context.vectors, frame->vectors, sizeof frame->vectors);
    return 1;
}

long thread_run(unsigned long *, thread_range, thread_call, int, struct thread_stats *);
int thread_concurrent(void);
#ifdef BUNDLE
unsigned long thread_call_site(const unsigned long *);
#endif
#if defined(LINXNU_CLIENT_EGL) || defined(LINXNU_SPAWN)
void thread_exec_mask(unsigned long *, int);
#endif

#ifdef LINXNU_THREADS
#include <poll.h>
#include <sys/types.h>

enum thread_resource { THREAD_MEMINFO, THREAD_UPTIME, THREAD_RESOURCES };
#ifdef LINXNU_DESKTOP_COMMANDS
enum { THREAD_POLL_LIMIT = 512 };
#else
enum { THREAD_POLL_LIMIT = 256 };
#endif
int thread_resource_read(enum thread_resource, char *, size_t);
void thread_interrupt_io(int);
long thread_interrupt_handler(int, unsigned long);
long thread_interrupt_masked(int, unsigned long, unsigned long);
int thread_poll(struct pollfd *, nfds_t, int);
ssize_t thread_stream(int, int, unsigned char *, size_t);
#endif
