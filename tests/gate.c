// SPDX-License-Identifier: GPL-2.0-only
#include <assert.h>
#include <string.h>
#include <stdio.h>
#include "gate.h"
static int count;
static long error;
static long invoke(long nr, long *args) {
    ++count;
    for (int i=1;i<6;++i) assert(args[i]==0);
    if (nr==172) { assert(!args[0]); return 17; }
    assert(nr==160 && args[0] && args[0]!=23);
    memcpy((void *)args[0],"Linux",5);
    return error;
}
static int copy_out(const void *buf, word dst, word n) {
    ++count;
    assert(n==390 && !strcmp(buf,"Linux"));
    return dst!=23;
}
int main(void) {
    const struct gate g={invoke,copy_out};
    assert(dispatch(&g,172,0)==17);
    assert(dispatch(&g,160,23)==0);
    assert(dispatch(&g,160,~0ul)==-14);
    error=-12;
    assert(dispatch(&g,160,23)==-12);
    for (word i=0;i<65536;i++)
        if (i!=160 && i!=172) assert(dispatch(&g,i,23)==-38);
    assert(dispatch(&g,(1ul<<32)+172,0)==-38);
    assert(count==6);
    puts("PASS syscall allowlist, error propagation and pointer isolation");
}
