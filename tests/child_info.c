#include "../threads/runtime.h"
#include <assert.h>
#include <signal.h>
#include <stdio.h>
#include <sys/wait.h>
#include <unistd.h>
#if defined(__linux__) && defined(__aarch64__)
#include <sys/ucontext.h>
#include <asm/sigcontext.h>
#endif

static void check_frame(const struct linux_child_info *out, const struct frame *frame, const siginfo_t *event) {
    assert(out->info.signo == 17 && !out->info.error && out->info.code == 1);
    assert(out->info.pid == event->si_pid && out->info.uid == event->si_uid && out->info.status == 42);
    assert(!out->context.flags && !out->context.link && !out->context.stack && !out->context.stack_size);
    assert(out->context.stack_flags == 2 && out->context.mask[0] == (1ul << 14));
    for (unsigned i = 0; i < 31; ++i) assert(out->context.regs[i] == 0x4000 + 4 * i);
    assert(out->context.sp == frame->sp && out->context.pc == 0x4078 && out->context.pstate == 0xa0000000);
    assert(out->context.magic == 0x46508001 && out->context.size == 528);
    assert(out->context.fpsr == frame->fpsr && out->context.fpcr == frame->fpcr);
    assert(!memcmp(out->context.vectors, frame->vectors, sizeof frame->vectors));
    for (size_t i = 0; i < sizeof out->info.reserved; ++i) assert(!out->info.reserved[i]);
    for (size_t i = 0; i < sizeof out->context.reserved; ++i) assert(!out->context.reserved[i]);
#if defined(__linux__) && defined(__aarch64__)
    siginfo_t info;
    ucontext_t context;
    struct fpsimd_context fp;
    _Static_assert(sizeof info == sizeof out->info && sizeof context == sizeof out->context, "ARM64 glibc ABI");
    memcpy(&info, &out->info, sizeof info);
    memcpy(&context, &out->context, sizeof context);
    assert(info.si_signo == SIGCHLD && info.si_code == CLD_EXITED && !info.si_errno);
    assert(info.si_pid == event->si_pid && info.si_uid == event->si_uid && info.si_status == event->si_status);
    assert(!info.si_utime && !info.si_stime && !context.uc_flags && !context.uc_link);
    assert(context.uc_stack.ss_flags == SS_DISABLE && !context.uc_stack.ss_sp && !context.uc_stack.ss_size);
    assert(sigismember(&context.uc_sigmask, SIGTERM) == 1 && sigismember(&context.uc_sigmask, SIGCHLD) == 0);
    const mcontext_t *cpu = &context.uc_mcontext;
    assert(!cpu->fault_address && cpu->sp == frame->sp && cpu->pc == frame->saved[11]);
    assert(cpu->pstate == 0xa0000000 && !memcmp(cpu->regs, out->context.regs, sizeof cpu->regs));
    memcpy(&fp, cpu->__reserved, sizeof fp);
    assert(fp.head.magic == FPSIMD_MAGIC && fp.head.size == sizeof fp);
    assert(fp.fpsr == frame->fpsr && fp.fpcr == frame->fpcr);
    assert(!memcmp(fp.vregs, frame->vectors, sizeof fp.vregs));
    struct _aarch64_ctx end;
    memcpy(&end, cpu->__reserved + sizeof fp, sizeof end);
    assert(!end.magic && !end.size);
    puts("PASS Linux ARM64 glibc siginfo, ucontext and FPSIMD record");
#endif
}

int main(void) {
    pid_t pid = fork();
    assert(pid >= 0);
    if (!pid) _exit(42);
    siginfo_t event = {0};
    assert(!waitid(P_PID, (id_t)pid, &event, WEXITED));
    assert(event.si_pid == pid && event.si_code == CLD_EXITED && event.si_status == 42);
    struct frame frame = {.sp = 0x7fff0000, .nzcv = 0xa0001234, .fpsr = 0x10, .fpcr = 1u << 24};
    for (unsigned i = 0; i < 18; ++i) frame.x[i] = 0x4000 + 4 * i;
    for (unsigned i = 0; i < 12; ++i) frame.saved[i] = 0x4000 + 4 * (19 + i);
    for (size_t i = 0; i < sizeof frame.vectors; ++i) frame.vectors[i] = (unsigned char)(i ^ (i >> 8));
    struct linux_child_info out;
    memset(&out, 0xa5, sizeof out);
    assert(linux_child_prepare(&out, pid, event.si_uid, 1, event.si_status, 1ul << 14, &frame, 0x4048));
    check_frame(&out, &frame, &event);
    assert(linux_child_prepare(&out, pid, 1100, 2, 15, 0, &frame, 0));
    assert(out.info.uid == 1100 && out.info.code == 2 && out.info.status == 15);
    assert(!linux_child_prepare(&out, 0, 1100, 1, 0, 0, &frame, 0));
    assert(!linux_child_prepare(&out, pid, 1100, 0, 0, 0, &frame, 0));
    assert(!linux_child_prepare(&out, pid, 1100, 1, 256, 0, &frame, 0));
    assert(!linux_child_prepare(&out, pid, 1100, 2, 0, 0, &frame, 0));
    assert(!linux_child_prepare(&out, pid, 1100, 3, 65, 0, &frame, 0));
    puts("PASS Linux child signal state, register ordering, termination status and bounds");
    return 0;
}
