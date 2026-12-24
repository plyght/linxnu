// SPDX-License-Identifier: GPL-2.0-only
#include "gate.h"

// One trusted fixture per Linux instance. Only the fixed name and the
// descriptor returned by its own open are valid in this RAM filesystem.
long probe_request(const struct gate *g, int (*copy_in)(void *,word,word), const word *r) {
    if (r[8]==160 || r[8]==172 || r[8]==221)
        return dispatch(g,r[8],r[0]);
    static long fd=-1;
    char path[]="linxnu.probe", buf[128];
    long a[6]={0};
    long n;
    if (r[8]==56 || r[8]==35) {
        if (fd!=-1 || r[0]!=(word)-100 || copy_in(buf,r[1],sizeof path)) return -14;
        for (unsigned i=0;i<sizeof path;i++) if (buf[i]!=path[i]) return -13;
        a[0]=-100; a[1]=(long)path;
        if (r[8]==35 && !r[2]) return g->invoke(35,a);
        if (r[8]!=56 || r[2]!=194 || r[3]!=384) return -22;
        a[2]=194; a[3]=384;
        n=g->invoke(56,a);
        if (n>=0) fd=n;
        return n;
    }
    if (fd<0 || r[0]!=(word)fd) return -9;
    a[0]=fd;
    switch (r[8]) {
    case 57:
        fd=-1;
        return g->invoke(57,a);
    case 62:
        if (r[1] || r[2]) return -22;
        return g->invoke(62,a);
    case 63: case 64:
        if (r[2]>sizeof buf) return -22;
        a[1]=(long)buf; a[2]=r[2];
        if (r[8]==64 && copy_in(buf,r[1],r[2])) return -14;
        n=g->invoke(r[8],a);
        if (n>a[2]) fail("invalid VFS length");
        if (n>0 && r[8]==63 && g->copy_out(buf,r[1],n)) return -14;
        return n;
    default: return -38;
    }
}
