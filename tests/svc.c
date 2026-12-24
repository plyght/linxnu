// SPDX-License-Identifier: GPL-2.0-only
// Test the adapter contract. This is not a copy of the XNU ABI.
#include <assert.h>
#include <stdio.h>
#include "gate.h"
typedef void *thread_t;
typedef struct { word x[29]; } arm_saved_state_t;
static word get_saved_state_reg(arm_saved_state_t *s, unsigned i) { return s->x[i]; }
static arm_saved_state_t *saved_state64(arm_saved_state_t *s) { return s; }
#include "../xnu/svc.h"
static long invoke(long n,long *args) { (void)args; assert(n==172); return 7; }
static int out(const void *s,word dst,word n) { (void)s;(void)dst;(void)n; return -1; }
int main(void) {
    int a,b;
    struct gate port={invoke,out};
    arm_saved_state_t s={.x={[0]=17,[8]=172,[16]=123}};
    assert(!linxnu_svc(NULL,&a,&s,0,&port));
    assert(!linxnu_svc(&a,&b,&s,0,&port));
    assert(s.x[0]==17);
    assert(linxnu_svc(&a,&a,&s,0,&port) && s.x[0]==7);
    assert(linxnu_svc(&a,&a,&s,0x80,&port) && s.x[0]==(word)-38);
    assert(linxnu_svc(&a,&a,&s,0,NULL) && s.x[0]==(word)-38);
    s.x[8]=9999;
    assert(linxnu_svc(&a,&a,&s,0,&port) && s.x[0]==(word)-38);
    assert(s.x[16]==123);
    puts("PASS Darwin isolation and tagged thread dispatch (test types)");
}
