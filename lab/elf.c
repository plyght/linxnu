// SPDX-License-Identifier: GPL-2.0-only
#include "host.h"
#include "elf.h"
// Only the compiled-in static probe. Exactly one read-only executable page.
// No relocation, interpreter, user-supplied image or general execve support.
struct header {
    unsigned char ident[16];
    unsigned short type, machine;
    unsigned version;
    word entry, phoff, shoff;
    unsigned flags;
    unsigned short size, entsize, count, shsize, shcount, shnames;
};
struct segment {
    unsigned type, flags;
    word offset, va, pa, filesz, memsz, align;
};
_Static_assert(sizeof(struct header)==64 && sizeof(struct segment)==56,"ELF64 layout");
int load_probe(const unsigned char *image, word n, unsigned char *page) {
    if (n<64 || (word)image%8) return -1;
    const struct header *e=(const void *)image;
    const unsigned char magic[]={127,'E','L','F',2,1,1};
    for (unsigned i=0;i<sizeof magic;i++) if (image[i]!=magic[i]) return -1;
    if (e->type!=2 || e->machine!=183 || e->version!=1 || e->entry!=PROBE_ADDR ||
        e->size!=64 || e->phoff!=64 || e->count!=1 || e->entsize!=56 || n<120) return -1;
    const struct segment *p=(const void *)(image+64);
    if (p->type!=1 || p->flags!=5 || p->va!=PROBE_ADDR || p->offset<120 ||
        p->filesz<4 || p->filesz!=p->memsz || p->memsz>16384 ||
        p->offset>n || p->filesz>n-p->offset) return -1;
    for (word i=0;i<16384;i++) page[i]=i<p->filesz ? image[p->offset+i] : 0;
    return 0;
}
