// SPDX-License-Identifier: GPL-2.0-only
#pragma once

// One naturally aligned 64-bit record for one indivisible resource bundle.
// The initial holder is A. A and B use identical code. No third writer.
typedef unsigned long ticket;
_Static_assert(sizeof(ticket) == 8, "requires LP64");
enum side { A, B };
enum phase { OWNED, REQUESTED, DRAINING, RELEASED, ATTACHING };
enum action { REQUEST, REFUSE, ACCEPT, RELEASE, CLAIM, FINISH };
struct channel { ticket value; };

static inline enum phase phase_of(ticket t) { return (enum phase)(t & 7); }
static inline enum side holder(ticket t) { return (enum side)((t >> 3) & 1); }
static inline ticket generation(ticket t) { return t >> 4; }
static inline ticket observe(const struct channel *c) {
    return __atomic_load_n(&c->value, __ATOMIC_ACQUIRE);
}
// Returns 1 on a successful compare/exchange. Stale, illegal and exhausted
// transactions return 0 without writing. Caller supplies its local identity.
int advance(struct channel *c, ticket expected, enum side actor, enum action op);
