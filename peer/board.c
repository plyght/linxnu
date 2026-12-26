// SPDX-License-Identifier: GPL-2.0-only
// QEMU virt only. Two instances of this file, linked into disjoint images.
// Each control CPU runs its own policy. CPU 2 moves itself after consent.
#include "host.h"
#include "peer.h"

#define PAGE 16384ul
#define UART 0x09000000ul
#define MAIL 0x50000000ul
#define SWITCH (MAIL+PAGE)
#define LOAN (SWITCH+PAGE)
#define PXN (1ul<<53)
#define UXN (1ul<<54)
#define RO (1ul<<7)
#define NORMAL (1ul<<10 | 3ul<<8 | 1ul<<2)
#define READ(reg) ({ word r; __asm__ volatile("mrs %0," #reg : "=r"(r)); r; })
#define WRITE(reg,v) __asm__ volatile("msr " #reg ",%0" :: "r"((word)(v)) : "memory")
#define CHECK(x) do { if (!(x)) fail(#x); } while (0)
#define TRANSFERS 64
#define LAST (TRANSFERS*2)
extern char base[],kernel_rw[],vectors[];
static word root[2048] __attribute__((section(".root"),aligned(PAGE)));
static word local[2048] __attribute__((aligned(PAGE)));
static word shared[2048] __attribute__((aligned(PAGE)));
static word tables_ready;
static int quiet;
static long fd;
static word secret;

// Only the first field constitutes the protocol. The rest is test telemetry
// and input. In particular, no test runner can grant a transfer.
struct fixture {
    struct channel link;
    word mode, online[2], checked, stopped[2], stall[2];
    char trace[LAST+1];
};
#define M ((struct fixture *)MAIL)
#define LINK (&M->link)
static word load(word *p) { return __atomic_load_n(p,__ATOMIC_ACQUIRE); }
static void publish(word *p,word n) { __atomic_store_n(p,n,__ATOMIC_RELEASE); }
static enum side me(void) { return (word)base==0x40000000ul ? A : B; }
static word remote(void) { return (word)base ^ 0x08000000ul; }
static void park(void) __attribute__((noreturn));
static void park(void) { for (;;) __asm__ volatile("wfe"); }

void console(const char *s,int n) {
    if (quiet) return;
    volatile unsigned *u=(void *)UART;
    while (n-->0) {
        while (u[6]&32) {}
        *u=(unsigned char)*s++;
    }
}
unsigned long long clock_ns(void) {
    word hz=READ(cntfrq_el0),t=READ(cntvct_el0);
    return t/hz*1000000000ul+(t%hz)*1000000000ul/hz;
}
void fail(const char *s) {
    quiet=0;
    puts_host("FAIL "); puts_host(s); puts_host("\n");
    park();
}
void report_fault(word esr,word pc,word far) {
    quiet=0;
    puts_host("ESR "); hex(esr); puts_host(" PC "); hex(pc);
    puts_host(" FAR "); hex(far); fail("exception");
}

static void install(void) {
    WRITE(mair_el1,0xff00);
    WRITE(ttbr0_el1,root);
    WRITE(tcr_el1,28 | 1ul<<8 | 1ul<<10 | 3ul<<12 | 2ul<<14 | 1ul<<23);
    __asm__ volatile("dsb sy; isb; tlbi vmalle1; dsb sy; isb" ::: "memory");
    WRITE(sctlr_el1,READ(sctlr_el1)|0x1005);
    __asm__ volatile("isb" ::: "memory");
}
static void setup(void) {
    // Each peer maps only its own 128 MiB, the UART, the protocol page,
    // the RX transition code and, initially for A only, the loan page.
    root[UART>>25]=(UART & ~((1ul<<25)-1)) | PXN | UXN | 1025;
    root[(word)base>>25]=(word)local|3;
    for (word i=1;i<4;i++)
        root[((word)base>>25)+i]=((word)base+(i<<25))|PXN|UXN|NORMAL|1;
    for (word i=0;i<2048;i++) {
        word p=(word)base+PAGE*i;
        word mode=p>=(word)base+0x280000 && p<(word)kernel_rw ? RO : PXN;
        local[i]=p|mode|UXN|NORMAL|3;
    }
    root[MAIL>>25]=(word)shared|3;
    shared[0]=MAIL|PXN|UXN|NORMAL|3;
    shared[1]=SWITCH|RO|UXN|NORMAL|3;
    if (me()==A) shared[2]=LOAN|PXN|UXN|NORMAL|3;
    __asm__ volatile("dsb sy" ::: "memory");
    publish(&tables_ready,1);
    install();
}
static int mapped(word va) {
    __asm__ volatile("at s1e1r,%0; isb" :: "r"(va) : "memory");
    return !(READ(par_el1)&1);
}
static void map_loan(int present) {
    shared[2]=present ? LOAN|PXN|UXN|NORMAL|3 : 0;
    // Both control and worker cores may have cached the former translation.
    __asm__ volatile("dsb ishst; tlbi vmalle1is; dsb ish; isb" ::: "memory");
    CHECK(mapped(LOAN)==present);
}
static void check_context(word cpu) {
    CHECK(((READ(id_aa64pfr0_el1)>>8)&15)==0); // No EL2 on this board
    CHECK(READ(CurrentEL)==4 && (READ(mpidr_el1)&255)==cpu);
    CHECK(READ(ttbr0_el1)==(word)root && READ(vbar_el1)==(word)vectors);
    CHECK(mapped((word)base) && !mapped(remote()) && mapped(MAIL));
}

// Each LKL instance has a distinct file with the same path and different
// contents. Only one CPU at a time ever enters a given UP Linux instance.
static void boot_linux(void) {
    quiet=1;
    linux_start((void *)((word)base+(32ul<<20)),96ul<<20);
    quiet=0;
    secret=0x4c494e5800000000ul | (word)base;
    static char path[]="peer";
    long open_args[]={-100,(long)path,194,384,0,0};
    fd=lkl_syscall(56,open_args);
    CHECK(fd>=0);
    long write_args[]={fd,(long)&secret,8,0,0,0};
    CHECK(lkl_syscall(64,write_args)==8);
}
static void verify_file(void) {
    word got=0;
    long args[]={fd,(long)&got,8,0,0,0};
    CHECK(lkl_syscall(67,args)==8 && got==secret); // pread64
}
static void halt_linux(void) {
    long args[]={fd,0,0,0,0,0};
    CHECK(lkl_syscall(57,args)==0);
    quiet=1;
    linux_stop();
    quiet=0;
}

static void worker(void) __attribute__((noreturn));
static void worker(void) {
    check_context(2);
    CHECK(mapped(LOAN));
    volatile word *page=(volatile word *)LOAN;
    for (word i=0;i<PAGE/sizeof(word);i++) CHECK(page[i]==0);
    for (word i=0;i<PAGE/sizeof(word);i++) page[i]=secret+i;
    for (;;) {
        ticket t=observe(LINK);
        CHECK(holder(t)==me());
        if (phase_of(t)==OWNED && load(&M->checked)==generation(t)) {
            verify_file();
            CHECK(page[0]==secret);
            CHECK(generation(t)<=LAST);
            M->trace[generation(t)]=me()==A ? 'A' : 'B';
            publish(&M->checked,generation(t)+1);
            if (generation(t)==LAST) park();
        }
        if (phase_of(t)!=DRAINING) continue;
        // Local calls have returned. No outstanding DMA or enabled IRQs
        // exist on this board. Only then scrub and drop our translation.
        for (word i=0;i<PAGE/sizeof(word);i++) {
            CHECK(page[i]==secret+i);
            page[i]=0;
        }
        map_loan(0);
        CHECK(advance(LINK,t,me(),RELEASE));
        ticket grant=observe(LINK);
        CHECK(phase_of(grant)==RELEASED);
        if (M->mode==1 && generation(t)==2) park(); // loss after irrevocable release
        typedef void (*jump_fn)(word,word,ticket);
        ((jump_fn)SWITCH)(remote()+0x210000,remote()+0x280004,grant);
        fail("transfer returned");
    }
}
void initial_worker(void) {
    while (!load(&tables_ready)) {}
    install();
    CHECK(me()==A);
    while (!load(&M->online[A]) || !load(&M->online[B])) {}
    worker();
}
void arrival(ticket grant) {
    check_context(2);
    CHECK(!mapped(LOAN));
    CHECK(advance(LINK,grant,me(),CLAIM));
    if (M->mode==2 && generation(grant)==2) park();
    map_loan(1);
    CHECK(advance(LINK,observe(LINK),me(),FINISH));
    worker();
}

static void print_trace(word count) {
    CHECK(count<=sizeof M->trace && load(&M->checked)==count);
    puts_host("CPU 2 file checks: ");
    console(M->trace,(int)count);
}

// Exercise timeout after release. Both anchors must continue executing,
// with neither reclaiming the page or treating a timeout as CPU arrival.
static void stalled(ticket t) {
    word until=clock_ns()+10000000;
    while (clock_ns()<until) CHECK(observe(LINK)==t);
    CHECK(!mapped(LOAN));
    CHECK(!advance(LINK,t,me(),REQUEST) && !advance(LINK,t,me(),ACCEPT));
    verify_file();
    publish(&M->stall[me()],1);
    if (me()==A) {
        while (!load(&M->stall[B])) {}
        CHECK(observe(LINK)==t);
        print_trace(2);
        puts_host(M->mode==1 ? "\nPASS stalled after release, both peers live, no reclaim\n" :
                                "\nPASS stalled after claim, both peers live, no reclaim\n");
    }
    park();
}
void control(word cpu) {
    setup();
    CHECK(cpu==(word)me());
    check_context(cpu);
    CHECK(mapped(LOAN)==(me()==A));
    boot_linux();
    if (me()==A) {
        volatile unsigned *uart=(void *)UART;
        uart[12]=0x301; // enable PL011 TX/RX on the test board
        while (!load(&M->online[B])) {}
        puts_host("EL1 peers online, two Linux ramfs instances\n");
    }
    publish(&M->online[me()],1);
    while (!load(&M->online[A]) || !load(&M->online[B])) {}

    word refusals=0,accepts=0;
    for (;;) {
        ticket t=observe(LINK);
        word seq=generation(t);
        if (phase_of(t)==OWNED && load(&M->checked)==seq+1) {
            // An older snapshot must never authorize an operation.
            if (observe(LINK)!=t) continue;
            if (seq==LAST) break;
            if (holder(t)!=me()) {
                CHECK(!mapped(LOAN));
                CHECK(advance(LINK,t,me(),REQUEST));
            }
        } else if (phase_of(t)==REQUESTED && holder(t)==me()) {
            CHECK(mapped(LOAN));
            // Scripted demand. Both sides exercise their veto before each grant.
            if (seq&1) {
                ++refusals;
                CHECK(advance(LINK,t,me(),REFUSE));
            } else {
                ++accepts;
                CHECK(advance(LINK,t,me(),ACCEPT));
            }
        } else if (seq==2 && ((M->mode==1 && phase_of(t)==RELEASED) ||
                             (M->mode==2 && phase_of(t)==ATTACHING))) {
            stalled(t);
        }
    }
    CHECK(refusals==TRANSFERS/2 && accepts==TRANSFERS/2);
    CHECK(mapped(LOAN)==(me()==A));
    halt_linux();
    publish(&M->stopped[me()],1);
    if (me()==A) {
        while (!load(&M->stopped[B])) {}
        print_trace(LAST+1);
        puts_host("\nPASS 64 refusals, 64 CPU and page transfers, 129 file checks, both halted\n");
    }
    park();
}
