// SPDX-License-Identifier: GPL-2.0-only
#include "peer.h"
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <unistd.h>

#define MAX_GEN (~0ul >> 4)
#define TRANSFERS 10000ul

static ticket record(ticket gen, int owner, int phase) {
    return gen * 16 + (ticket)owner * 8 + (ticket)phase;
}

// Initialization and peer identity are trusted. We test local transition rules,
// including structurally valid states that a fresh channel would never reach.
// Independent transition table. Only REQUEST consumes a generation.
// Only CLAIM changes the holder. Reserved phase encodings have no edges.
static const struct edge {
    int from, op, by_other, to;
} edges[] = {
    {OWNED,     REQUEST, 1, REQUESTED},
    {REQUESTED, REFUSE,  0, OWNED},
    {REQUESTED, ACCEPT,  0, DRAINING},
    {DRAINING,  RELEASE, 0, RELEASED},
    {RELEASED,  CLAIM,   1, ATTACHING},
    {ATTACHING, FINISH,  0, OWNED}
};

static void check_table(ticket gen, int owner, int phase) {
    ticket before=record(gen,owner,phase);
    assert(generation(before)==gen && (int)holder(before)==owner);
    assert((int)phase_of(before)==phase);
    for (int actor=-1;actor<=2;actor++) {
        for (int op=-1;op<=FINISH+1;op++) {
            ticket after=before;
            for (unsigned i=0;i<sizeof edges/sizeof edges[0];i++) {
                const struct edge *e=&edges[i];
                if (phase!=e->from || op!=e->op || actor!=(owner^e->by_other)) continue;
                if (op==REQUEST && gen==MAX_GEN) continue;
                after=record(gen+(op==REQUEST),owner^(op==CLAIM),e->to);
            }
            struct channel c={before};
            assert(advance(&c,before,actor,op)==(after!=before));
            assert(observe(&c)==after);
            // Even a legal edge must not commit against a different generation.
            c.value=before^16;
            assert(!advance(&c,before,actor,op));
            assert(observe(&c)==(before^16));
        }
    }
}

// A stopped participant must never allow the other side to force progress.
static void stall(struct channel *c, enum side actor) {
    ticket t=observe(c);
    for (int i=0;i<100;i++)
        for (int op=REQUEST;op<=FINISH;op++)
            assert(!advance(c,t,actor,op));
    assert(observe(c)==t);
}

static void refusal_and_stalls(void) {
    struct channel c={0};
    assert(advance(&c,0,B,REQUEST));
    ticket rejected=observe(&c);
    assert(advance(&c,rejected,A,REFUSE));
    assert(observe(&c)==record(1,A,OWNED));
    assert(!advance(&c,0,B,REQUEST));
    assert(advance(&c,observe(&c),B,REQUEST));
    assert(!advance(&c,rejected,A,ACCEPT));
    stall(&c,B);
    assert(advance(&c,observe(&c),A,ACCEPT));
    stall(&c,B);
    assert(advance(&c,observe(&c),A,RELEASE));
    stall(&c,A);
    assert(advance(&c,observe(&c),B,CLAIM));
    stall(&c,A);
    assert(advance(&c,observe(&c),B,FINISH));
    assert(observe(&c)==record(2,B,OWNED));
}

// Two owner callbacks compete to decide the very same request.
struct race {
    struct channel c;
    atomic_int ready;
    int accepted;
};
static void rendezvous(struct race *r) {
    atomic_fetch_add(&r->ready,1);
    while (atomic_load(&r->ready)<2) sched_yield();
}
static void *accept_request(void *arg) {
    struct race *r=arg;
    rendezvous(r);
    r->accepted=advance(&r->c,record(1,A,REQUESTED),A,ACCEPT);
    return NULL;
}
static void race_decisions(void) {
    struct race r={.c={record(1,A,REQUESTED)}};
    pthread_t worker;
    atomic_init(&r.ready,0);
    assert(!pthread_create(&worker,NULL,accept_request,&r));
    rendezvous(&r);
    int refused=advance(&r.c,record(1,A,REQUESTED),A,REFUSE);
    assert(!pthread_join(worker,NULL));
    assert(refused+r.accepted==1);
    assert(observe(&r.c)==record(1,A,refused ? OWNED : DRAINING));
}

static struct channel shared;
static ticket payload; // Ordinary RAM published by RELEASE and consumed after CLAIM.
static void *peer(void *arg) {
    enum side me=*(enum side *)arg;
    for (;;) {
        ticket t=observe(&shared);
        int mine=holder(t)==me;
        enum phase phase=phase_of(t);
        if (phase==OWNED && generation(t)==TRANSFERS) break;
        if (phase==OWNED && !mine) {
            assert(advance(&shared,t,me,REQUEST));
        } else if (phase==REQUESTED && mine) {
            assert(advance(&shared,t,me,ACCEPT));
        } else if (phase==DRAINING && mine) {
            payload=generation(t);
            assert(advance(&shared,t,me,RELEASE));
        } else if (phase==RELEASED && !mine) {
            assert(advance(&shared,t,me,CLAIM));
            assert(payload==generation(t));
        } else if (phase==ATTACHING && mine) {
            assert(advance(&shared,t,me,FINISH));
        } else {
            sched_yield();
        }
    }
    return NULL;
}

int main(void) {
    alarm(60); // Fail the test if a worker hangs. Never mutate the channel on timeout.
    const ticket gens[]={0,1,2,MAX_GEN-1,MAX_GEN};
    for (unsigned i=0;i<sizeof gens/sizeof gens[0];i++)
        for (int owner=A;owner<=B;owner++)
            for (int phase=0;phase<8;phase++)
                check_table(gens[i],owner,phase);
    refusal_and_stalls();
    for (int i=0;i<32;i++) race_decisions();
    enum side a=A,b=B;
    pthread_t worker;
    assert(!pthread_create(&worker,NULL,peer,&a));
    peer(&b);
    assert(!pthread_join(worker,NULL));
    assert(observe(&shared)==record(TRANSFERS,A,OWNED));
    assert(payload==TRANSFERS);
    puts("PASS peer transitions, stale tickets, stalls, decision races and 10000 transfers");
}
