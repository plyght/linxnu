// SPDX-License-Identifier: GPL-2.0-only
// Single CPU, cooperative AAPCS64 fibers. All kernel objects use
// -mgeneral-regs-only and reserve x18. Never switches translation tables.
.text
.macro save dst
 stp x19,x20,[\dst,#0]
 stp x21,x22,[\dst,#16]
 stp x23,x24,[\dst,#32]
 stp x25,x26,[\dst,#48]
 stp x27,x28,[\dst,#64]
 stp x29,x30,[\dst,#80]
 mov x9,sp
 str x9,[\dst,#96]
.endm
.global fiber_switch
fiber_switch:
 save x0
 mov x0,x1
 b restore
.global jump_set
jump_set:
 save x0
 br x1
.global jump_back
jump_back:
restore:
 ldp x19,x20,[x0,#0]
 ldp x21,x22,[x0,#16]
 ldp x23,x24,[x0,#32]
 ldp x25,x26,[x0,#48]
 ldp x27,x28,[x0,#64]
 ldp x29,x30,[x0,#80]
 ldr x9,[x0,#96]
 mov sp,x9
 ret
