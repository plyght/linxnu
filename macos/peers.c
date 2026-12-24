// SPDX-License-Identifier: GPL-2.0-only
// Two ordinary processes, each with its own Linux kernel library. Only the
// message record and a single scratch page are shared. No processor control.
#include "port.h"
#include "peer.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sched.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>
#include <time.h>

#define COUNT 256
#define REQUIRE(x) do { if (!(x)) { fprintf(stderr,"peer %u failed: %s\n", (unsigned)side,#x); return 1; } } while (0)
static struct rendezvous {
    struct channel link;
    unsigned ready[2];
} *state;
static char *page;
static size_t bytes;
static enum side side;

static unsigned long long now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC,&t)) abort();
    return 1000000000ull*t.tv_sec+t.tv_nsec;
}
static void output(const char *s,int n) {
    if (n>0) fwrite(s,1,(size_t)n,stderr);
}
static int exercise(linux_uname_fn linux_uname, service_fn service, syscall_fn linux_call) {
    (void)linux_call;
    (void)service;
    unsigned grants=0, visits=0, refusals=0;
    // The first request in each direction arrives while the current peer
    // still has work. It declines, uses the page, then allows the retry.
    REQUIRE(!mprotect(page,bytes,side==A ? PROT_READ|PROT_WRITE : PROT_NONE));
    __atomic_store_n(&state->ready[side],1,__ATOMIC_RELEASE);
    while (!__atomic_load_n(&state->ready[1-side],__ATOMIC_ACQUIRE)) sched_yield();
    for (;;) {
        ticket t=observe(&state->link);
        int mine=holder(t)==side;
        if (phase_of(t)==OWNED && generation(t)==COUNT*2) break;
        if (phase_of(t)==OWNED && !mine) {
            REQUIRE(advance(&state->link,t,side,REQUEST));
        } else if (phase_of(t)==REQUESTED && mine) {
            if (generation(t)&1) {
                REQUIRE(advance(&state->link,t,side,REFUSE));
                ++refusals;
                for (size_t i=0;i<bytes;i++) REQUIRE(!page[i]);
                REQUIRE(!linux_uname(page) && !strcmp(page,"Linux"));
                ++visits;
            } else {
                REQUIRE(advance(&state->link,t,side,ACCEPT));
                memset(page,0,bytes);
                REQUIRE(!mprotect(page,bytes,PROT_NONE));
                REQUIRE(advance(&state->link,observe(&state->link),side,RELEASE));
            }
        } else if (phase_of(t)==RELEASED && !mine) {
            REQUIRE(advance(&state->link,t,side,CLAIM));
            REQUIRE(!mprotect(page,bytes,PROT_READ|PROT_WRITE));
            ++grants;
            REQUIRE(advance(&state->link,observe(&state->link),side,FINISH));
        } else sched_yield();
    }
    REQUIRE(grants==COUNT/2 && visits==grants && refusals==grants);
    return 0;
}

static int run(void) {
    alarm(45);
    size_t n=96ul<<20;
    void *arena=calloc(1,n);
    REQUIRE(arena);
    long switches=linxnu_run(arena,n,output,now,exercise);
    free(arena);
    REQUIRE(switches>0);
    return 0;
}
int main(void) {
    long size=sysconf(_SC_PAGESIZE);
    REQUIRE(size>=4096 && size<=65536 && __atomic_always_lock_free(sizeof(ticket),0));
    bytes=(size_t)size;
    state=mmap(NULL,bytes*2,PROT_READ|PROT_WRITE,MAP_ANON|MAP_SHARED,-1,0);
    REQUIRE(state!=MAP_FAILED);
    page=(char *)state+bytes;
    // Fork before initializing either kernel. No third process drives policy.
    pid_t pid=fork();
    REQUIRE(pid>=0);
    side=pid==0 ? B : A;
    int error=run();
    if (pid==0) _exit(error);
    int status;
    REQUIRE(waitpid(pid,&status,0)==pid && WIFEXITED(status) && !WEXITSTATUS(status));
    REQUIRE(!error && observe(&state->link)==(ticket)(COUNT*2)<<4);
    REQUIRE(!munmap(state,bytes*2));
    printf("PASS two independent EL0 LKL processes, %u page transfers, %zu bytes per page\n",
           COUNT,bytes);
    return 0;
}
