// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include "gate.h"

/*
 * Source adapter for xnu-12377.121.6, osfmk/arm64/sleh.c.
 * Caller supplies the XNU context types/accessors. Call only after the
 * ESR_EC_SVC_64 EL0 and 64-bit checks. No dynamic registration or hooks.
 *
 * A NULL owner is an ordinary Darwin thread. A non-NULL owner MUST be a
 * lifetime-pinned XNU thread reference held for the entire dispatch. Never
 * infer guest identity from EL0 registers. An enrolled Linux thread cannot
 * fall through to Mach or BSD on an unrecognized call.
 */
static inline int
linxnu_svc(thread_t owner, thread_t running, arm_saved_state_t *state,
           word esr, const struct gate *port)
{
    if (!owner || owner != running) return 0;
    long value=-38;
    if (port && port->invoke && port->copy_out && !(esr & 0xffff)) {
        value=dispatch(port,get_saved_state_reg(state,8),get_saved_state_reg(state,0));
    }
    saved_state64(state)->x[0]=(word)value;
    return 1;
}
