// SPDX-License-Identifier: GPL-2.0-only
// QEMU virt cold reset only. CPU 0 and 2 start in A, CPU 1 starts in B.
// No run-time firmware service or EL2. EL3 vectors park on any exception.
.section .text
.global reset
reset:
    msr daifset,#15
    adr x9,park_vectors
    msr vbar_el3,x9
    mov x9,#0x431
    msr scr_el3,x9
    mov x9,#0x3c5
    msr spsr_el3,x9
    mrs x9,mpidr_el1
    and x9,x9,#255
    cmp x9,#1
    mov x10,#0x40280000
    mov x11,#0x48280000
    csel x9,x11,x10,eq
    msr elr_el3,x9
    isb
    eret
.balign 2048
park_vectors:
.rept 16
    b .
    .balign 128
.endr
