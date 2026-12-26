// SPDX-License-Identifier: GPL-2.0-only
// Unprivileged native ABI test, using the same host and LKL as the EL1 lab.
// Only fixed-prototype, integer-only calls cross the AAPCS64/Darwin boundary.
#include "gate.h"
#include "port.h"
static void (*log_fn)(const char *, int);
static unsigned long long (*now_fn)(void);
void console(const char *s,int n) { log_fn(s,n); }
unsigned long long clock_ns(void) { return now_fn(); }
void fail(const char *s) { puts_host(s); __builtin_trap(); }
extern int check_fixture(void);
static char uts[390];
static int copy_out(const void *s,word dst,word n) {
    if (dst!=(word)uts || n!=sizeof uts) return -1;
    for (word i=0;i<n;i++) uts[i]=((const char *)s)[i];
    return 0;
}
static long linux_uname(char *dst) {
    long args[6]={(long)dst,0,0,0,0,0};
    return lkl_syscall(160,args);
}
long linxnu_run(void *arena,word bytes,void (*output)(const char *,int),
                  unsigned long long (*now)(void), exercise_fn exercise) {
    log_fn=output;
    now_fn=now;
    linux_start_hosted(arena,bytes);
    const struct gate g={lkl_syscall,copy_out};
    long pid=dispatch(&g,172,0);
    long rc=dispatch(&g,160,(word)uts);
    puts_host("LKL uname: ");
    console(uts,5);
    puts_host("\n");
    int error=check_fixture() || check_stream();
    if (!error && exercise) error=exercise(linux_uname, shell_call, linux_syscall);
    linux_stop();
    if (error || pid!=1 || rc || uts[0]!='L' || uts[1]!='i' || uts[2]!='n' ||
        uts[3]!='u' || uts[4]!='x') return -1;
    return (long)switch_count();
}
