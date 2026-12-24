// SPDX-License-Identifier: GPL-2.0-only
#include "gate.h"
#include "elf.h"
extern unsigned char image_start[],image_end[];
#define PAGE 16384ul
#define RAM 0x40000000ul
#define UART 0x09000000ul
#define PXN (1ul<<53)
#define UXN (1ul<<54)
#define USER (1ul<<6)
#define RO (1ul<<7)
#define NORMAL (1ul<<10 | 3ul<<8 | 1ul<<2)
#define READ_REG(reg,out) __asm__ volatile("mrs %0," #reg : "=r"(out))
#define WRITE_REG(reg,v) __asm__ volatile("msr " #reg ",%0" :: "r"((word)(v)) : "memory")
extern char user_rx[],user_rw[],kernel_rw[];
extern void enter_probe(void) __attribute__((noreturn));
static word l2[2048] __attribute__((aligned(PAGE)));
static word l3[2048] __attribute__((aligned(PAGE)));
static unsigned calls;

void console(const char *s, int n) {
    volatile unsigned *u=(void *)UART;
    while (n-->0) {
        while (u[6] & 32) {}
        *u=(unsigned char)*s++;
    }
}
unsigned long long clock_ns(void) {
    word t,hz;
    READ_REG(cntfrq_el0,hz);
    READ_REG(cntvct_el0,t);
    return t/hz*1000000000ul + (t%hz)*1000000000ul/hz;
}
void fail(const char *s) {
    puts_host("FAIL "); puts_host(s); puts_host("\n");
    for (;;) __asm__ volatile("wfe");
}
void report_fault(word esr, word pc, word far) {
    puts_host("ESR "); hex(esr); puts_host(" PC "); hex(pc);
    puts_host(" FAR "); hex(far); fail(" unexpected exception");
}
static void lab_mmu(void) {
    // QEMU virt board only. The eventual Mac host must keep XNU's own pmap.
    // 36-bit VA, 16KiB granule, first 32MiB of RAM split into W^X pages.
    l2[UART>>25]=(UART & ~((1ul<<25)-1)) | PXN | UXN | 1025;
    for (int i=1; i<8; i++)
        l2[(RAM>>25)+i]=(RAM+((word)i<<25)) | PXN | UXN | NORMAL | 1;
    l2[RAM>>25]=(word)l3|3;
    for (int i=0; i<2048; ++i) {
        word p=RAM+PAGE*i;
        word mode=p==(word)user_rx ? USER|RO|PXN : p==(word)user_rw ? USER|PXN|UXN :
                  p<(word)kernel_rw ? RO|UXN : PXN|UXN;
        l3[i]=p|mode|NORMAL|3;
    }
    WRITE_REG(mair_el1,0xff00);
    WRITE_REG(ttbr0_el1,l2);
    WRITE_REG(tcr_el1,28 | 1ul<<8 | 1ul<<10 | 3ul<<12 | 2ul<<14 | 1ul<<23);
    __asm__ volatile("dsb sy; isb; tlbi vmalle1; dsb sy; isb" ::: "memory");
    word sctlr;
    READ_REG(sctlr_el1,sctlr);
    WRITE_REG(sctlr_el1,sctlr|0x1005);
    __asm__ volatile("isb" ::: "memory");
}
static int copy_out(const void *src, word dst, word n) {
    if (n>PAGE || dst-(word)user_rw > PAGE-n) return -1;
    for (word i=0;i<n;i++) ((char *)dst)[i]=((const char *)src)[i];
    return 0;
}
static int copy_in(void *dst, word src, word n) {
    if (n>16384 || (src-(word)user_rw>16384-n && src-(word)user_rx>16384-n)) return -1;
    for (word i=0;i<n;i++) ((char *)dst)[i]=((const char *)src)[i];
    return 0;
}
static const struct gate gate={lkl_syscall,copy_out};
// Lab-only file experiment. Never expose arbitrary paths or host descriptors.
static long vfs_call(word *r) {
    static long fd=-1;
    char path[]="linxnu.probe", buf[128];
    long a[6]={0};
    long n;
    if (r[8]==56 || r[8]==35) {
        if (fd!=-1 || r[0]!=(word)-100 || copy_in(buf,r[1],sizeof path)) return -14;
        for (unsigned i=0;i<sizeof path;i++) if (buf[i]!=path[i]) return -13;
        a[0]=-100; a[1]=(long)path;
        if (r[8]==35 && !r[2]) return lkl_syscall(35,a);
        if (r[8]!=56 || r[2]!=194 || r[3]!=384) return -22;
        a[2]=194; a[3]=384;
        n=lkl_syscall(56,a);
        if (n>=0) fd=n;
        return n;
    }
    if (fd<0 || r[0]!=(word)fd) return -9;
    a[0]=fd;
    switch (r[8]) {
    case 57:
        fd=-1;
        return lkl_syscall(57,a);
    case 62:
        if (r[1] || r[2]) return -22;
        return lkl_syscall(62,a);
    case 63: case 64:
        if (r[2]>sizeof buf) return -22;
        a[1]=(long)buf; a[2]=r[2];
        if (r[8]==64 && copy_in(buf,r[1],r[2])) return -14;
        n=lkl_syscall(r[8],a);
        if (n>a[2]) fail("invalid VFS length");
        if (n>0 && r[8]==63 && copy_out(buf,r[1],n)) return -14;
        return n;
    default: return -38;
    }
}
void trap(word *r, word esr) {
    if ((esr>>26)!=0x15 || (esr&0xffff)) fail("not Linux svc 0");
    if (r[8]==93) {
        if (r[0] || calls!=10 || !switch_count()) fail("probe assertions");
        puts_host("EL0 ELF and RAM filesystem passed, halting Linux\n");
        linux_stop();
        puts_host("PASS Linux halted, EL1 fiber switches 0x");
        hex(switch_count()); puts_host("\n");
        for (;;) __asm__ volatile("wfe");
    }
    ++calls;
    if (r[8]==160 || r[8]==172 || r[8]==221)
        r[0]=dispatch(&gate,r[8],r[0]);
    else
        r[0]=vfs_call(r);
    puts_host("EL0 SVC x8=0x"); hex(r[8]); puts_host(" result=0x"); hex(r[0]);
    puts_host("\n");
}
void lab_start(void) {
    word el;
    READ_REG(CurrentEL,el);
    if (el!=4) fail("requires EL1");
    puts_host("EL1 host online\n");
    if ((word)user_rx!=PROBE_ADDR ||
        load_probe(image_start,(word)image_end-(word)image_start,(void *)user_rx))
        fail("invalid embedded ELF");
    lab_mmu();
    puts_host("16 KiB stage 1 active\n");
    linux_start((void *)0x42000000,96ul<<20);
    puts_host("Linux returned control to EL1 host\n");
    enter_probe();
}
