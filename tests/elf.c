// SPDX-License-Identifier: GPL-2.0-only
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "../lab/elf.h"
int main(void) {
    _Alignas(8) unsigned char img[124]={127,'E','L','F',2,1,1,[16]=2,[18]=183,
        [20]=1,[27]=0x41,[32]=64,[52]=64,[54]=56,[56]=1,
        [64]=1,[68]=5,[72]=120,[83]=0x41,[96]=4,[104]=4,[120]=42};
    unsigned char dst[16384];
    memset(dst,0x55,sizeof dst);
    for (unsigned n=0;n<sizeof img;n++) assert(load_probe(img,n,dst)<0);
    assert(dst[0]==0x55);
    assert(load_probe(img,sizeof img,dst)==0 && dst[0]==42 && !dst[16383]);
    unsigned fields[]={0,4,5,16,18,20,24,32,52,54,56,64,68,72,80,96,104};
    for (unsigned i=0;i<sizeof fields/sizeof fields[0];i++) {
        img[fields[i]]^=2;
        assert(load_probe(img,sizeof img,dst)<0);
        img[fields[i]]^=2;
    }
    memset(img+72,255,8);
    assert(load_probe(img,sizeof img,dst)<0);
    puts("PASS ELF bounds, architecture, permissions and entry checks");
}
