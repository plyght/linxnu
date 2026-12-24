// SPDX-License-Identifier: GPL-2.0-only
#include "gate.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const char path[]="linxnu.probe";
static char bytes[128]="contents";
static int invoked;
void fail(const char *s) { (void)s; abort(); }
static int copy_in(void *dst,word src,word n) {
    if (src!=1 || n!=sizeof path) return -1;
    memcpy(dst,path,n);
    return 0;
}
static int copy_out(const void *src,word dst,word n) {
    if (dst!=2 || n>sizeof bytes) return -1;
    memcpy(bytes,src,n);
    return 0;
}
static long invoke(long nr,long *a) {
    ++invoked;
    if (nr==56 || nr==35) {
        assert(a[0]==-100 && !strcmp((const char *)a[1],path));
        assert(a[1]!=1);
        return nr==56 ? 7 : 0;
    }
    assert(a[0]==7);
    if (nr==57) return 0;
    assert(nr==63 && a[1]!=2 && a[2]==8);
    memcpy((void *)a[1],"replaced",8);
    return 8;
}
static long request(word nr,word x,word y,word z) {
    const word regs[]={x,y,z,384,0,0,0,0,nr};
    const struct gate g={invoke,copy_out};
    return probe_request(&g,copy_in,regs);
}
int main(void) {
    assert(request(56,-100,0,194)==-14);
    assert(request(56,-100,1,0)==-22);
    assert(request(56,-100,1,194)==7);
    assert(request(56,-100,1,194)==-14);
    assert(request(63,1,2,8)==-9);
    assert(request(64,7,1,129)==-22);
    assert(request(64,7,0,8)==-14);
    assert(request(35,-100,1,0)==-14);
    assert(invoked==1);
    assert(request(63,7,3,8)==-14 && !memcmp(bytes,"contents",8));
    assert(request(63,7,2,8)==8 && !memcmp(bytes,"replaced",8));
    assert(request(57,7,0,0)==0);
    assert(request(57,7,0,0)==-9);
    assert(request(35,-100,1,0)==0);
    assert(invoked==5);
    puts("PASS RAM file descriptor lifetime, copy bounds and rejected requests");
}
