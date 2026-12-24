// SPDX-License-Identifier: GPL-2.0-only
#include "blood_gate.h"
#include "gate.h"
#include <assert.h>
#include <stdio.h>

static long invoked(long nr, long *args) {
    (void)nr; (void)args;
    return 0;
}
static int copied(const void *src, word dst, word n) {
    (void)src; (void)dst; (void)n;
    return 0;
}
static void compare(word nr) {
    struct gate g={invoked,copied};
    int allowed=gate_allowed(nr);
    assert(!blood_last_trap_code());
    assert(allowed==(dispatch(&g,nr,0)!=-38));
}
int main(void) {
    if (blood_thread_enter()!=0) return 1;
    for (word nr=0;nr<65536;nr++) {
        compare(nr);
        compare((1ul<<32)+nr);
    }
    compare(~0ul);
    blood_thread_leave();
    puts("PASS Blood and C syscall policy agree on 131073 inputs");
}
