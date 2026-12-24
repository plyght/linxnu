// SPDX-License-Identifier: GPL-2.0-only
#include "gate.h"
long dispatch(const struct gate *g, word nr, word arg0) {
    long args[6]={0};
    char uts[6*65]={0}; // Linux struct new_utsname
    switch (nr) {
    case 172:
        return g->invoke(172,args);
    case 160: {
        args[0]=(long)uts;
        long rc=g->invoke(160,args);
        if (rc) return rc;
        return g->copy_out(uts,arg0,sizeof uts) ? -14 : 0;
    }
    default:
        return -38;
    }
}
