// SPDX-License-Identifier: GPL-2.0-only
#include "gate.h"

extern char fixture_body[],fixture_end[];
extern long run_fixture(void);
static word scratch;
static unsigned calls;
static int copy_in(void *dst,word src,word n) {
    word size=(word)fixture_end-(word)fixture_body;
    if (n>size || src-(word)fixture_body>size-n) return -1;
    for (word i=0;i<n;i++) ((char *)dst)[i]=((const char *)src)[i];
    return 0;
}
static int copy_out(const void *src,word dst,word n) {
    if (n>1024 || dst-scratch>1024-n) return -1;
    for (word i=0;i<n;i++) ((char *)dst)[i]=((const char *)src)[i];
    return 0;
}
long fixture_service(const word *regs,word stack) {
    static const word expected[]={172,160,160,221,56,64,62,63,57,35};
    if (calls>=sizeof expected/sizeof *expected || regs[8]!=expected[calls])
        fail("unexpected fixture call");
    ++calls;
    scratch=stack;
    const struct gate g={lkl_syscall,copy_out};
    long result=probe_request(&g,copy_in,regs);
    scratch=0;
    return result;
}
int check_fixture(void) {
    if (run_fixture() || calls!=10) return -1;
    puts_host("PASS hosted ARM64 probe, 10 calls, Linux ramfs round trip and unlink\n");
    return 0;
}
