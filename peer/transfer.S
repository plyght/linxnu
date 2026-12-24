// SPDX-License-Identifier: GPL-2.0-only
// One shared RX page. No stack, policy, memory access or return to the
// sender. x0 = recipient translation root, x1 = recipient entry, x2 = ticket.
// Both sides agree on the same stage-1 format and trampoline mapping.
.text
    dsb sy
    clrex
    msr ttbr0_el1,x0
    isb
    tlbi vmalle1
    dsb sy
    isb
    mov x0,x2
    br x1
