// SPDX-License-Identifier: GPL-2.0-only
.section .start,"ax"
.global cold
cold:
    b boot
    b arriving
boot:
    mrs x0,mpidr_el1
    and x0,x0,#255
    cmp x0,#2
    b.eq first_worker
    ldr x1,=control_top
    mov sp,x1
    adr x1,vectors
    msr vbar_el1,x1
    isb
    bl control
    b .
first_worker:
    ldr x1,=worker_top
    mov sp,x1
    adr x1,vectors
    msr vbar_el1,x1
    isb
    bl initial_worker
    b .
arriving:
    ldr x1,=worker_top
    mov sp,x1
    adr x1,vectors
    msr vbar_el1,x1
    msr tpidr_el1,xzr
    isb
    bl arrival
    b .
.ltorg
.balign 2048
.global vectors
vectors:
.rept 16
    b fault
    .balign 128
.endr
fault:
    mrs x0,esr_el1
    mrs x1,elr_el1
    mrs x2,far_el1
    bl report_fault
    b .
