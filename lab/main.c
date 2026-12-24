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
#ifdef TERMINAL
extern word terminal_prepare(word *root, word *stack);
extern void enter_probe(word,word) __attribute__((noreturn));
#else
extern void enter_probe(void) __attribute__((noreturn));
static unsigned calls;
#endif
static word l2[2048] __attribute__((aligned(PAGE)));
static word l3[2048] __attribute__((aligned(PAGE)));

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
#ifdef TERMINAL
        word mode=p<(word)kernel_rw ? RO|UXN : PXN|UXN;
#else
        word mode=p==(word)user_rx ? USER|RO|PXN : p==(word)user_rw ? USER|PXN|UXN :
                  p<(word)kernel_rw ? RO|UXN : PXN|UXN;
#endif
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
#ifndef TERMINAL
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
    r[0]=probe_request(&gate,copy_in,r);
    puts_host("EL0 SVC x8=0x"); hex(r[8]); puts_host(" result=0x"); hex(r[0]);
    puts_host("\n");
}
#endif
void lab_start(void) {
    word el;
    READ_REG(CurrentEL,el);
    if (el!=4) fail("requires EL1");
    puts_host("EL1 host online\n");
#ifdef TERMINAL
    word sp,entry=terminal_prepare(l2,&sp);
    WRITE_REG(cpacr_el1,3ul<<20);
    WRITE_REG(cntkctl_el1,2);
#else
    if ((word)user_rx!=PROBE_ADDR ||
        load_probe(image_start,(word)image_end-(word)image_start,(void *)user_rx))
        fail("invalid embedded ELF");
#endif
    lab_mmu();
    puts_host("16 KiB stage 1 active\n");
    linux_start((void *)0x42000000,96ul<<20);
    puts_host("Linux returned control to EL1 host\n");
#ifdef TERMINAL
    if (check_stream()) fail("stream check");
    puts_host("BusyBox ready\n");
    enter_probe(entry,sp);
#else
    enter_probe();
#endif
}
