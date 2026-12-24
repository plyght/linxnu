// SPDX-License-Identifier: GPL-2.0-only
#include "peer.h"

int advance(struct channel *c, ticket expected, enum side actor, enum action op) {
    enum side owner=holder(expected);
    enum phase from=phase_of(expected), to;
    ticket seq=generation(expected);
    if (actor!=A && actor!=B) return 0;
    switch (op) {
    case REQUEST:
        if (actor==owner || from!=OWNED || seq==(~0ul>>4)) return 0;
        ++seq;
        to=REQUESTED;
        break;
    case REFUSE:
    case ACCEPT:
        if (actor!=owner || from!=REQUESTED) return 0;
        to=op==REFUSE ? OWNED : DRAINING;
        break;
    case RELEASE:
        if (actor!=owner || from!=DRAINING) return 0;
        to=RELEASED;
        break;
    case CLAIM:
        if (actor==owner || from!=RELEASED) return 0;
        owner=actor;
        to=ATTACHING;
        break;
    case FINISH:
        if (actor!=owner || from!=ATTACHING) return 0;
        to=OWNED;
        break;
    default:
        return 0;
    }
    ticket next=(seq<<4) | ((ticket)owner<<3) | (ticket)to;
    return __atomic_compare_exchange_n(&c->value,&expected,next,0,
                                       __ATOMIC_ACQ_REL,__ATOMIC_ACQUIRE);
}
