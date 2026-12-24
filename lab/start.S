// SPDX-License-Identifier: GPL-2.0-only
.section .start,"ax"
.global _start
_start:
 msr daifset,#15
 msr spsel,#1
 ldr x0,=stack_top
 mov sp,x0
 adr x0,vectors
 msr vbar_el1,x0
 isb
 bl lab_start
 b .
.global enter_probe
enter_probe:
 ldr x0,=user_rx
 msr elr_el1,x0
 ldr x0,=user_rw+16384
 msr sp_el0,x0
 mov x0,#0x3c0
 msr spsr_el1,x0
 eret

.balign 2048
vectors:
.rept 8
 b fault
 .balign 128
.endr
 b svc
 .balign 128
.rept 7
 b fault
 .balign 128
.endr

fault:
 mrs x0,esr_el1
 mrs x1,elr_el1
 mrs x2,far_el1
 bl report_fault
 b .

svc:
 // This test runs one immutable, trusted EL0 probe. Save all GPRs that
 // an ordinary Linux system call must preserve, including x8 and LR.
 sub sp,sp,#256
 stp x0,x1,[sp,#0]
 stp x2,x3,[sp,#16]
 stp x4,x5,[sp,#32]
 stp x6,x7,[sp,#48]
 stp x8,x9,[sp,#64]
 stp x10,x11,[sp,#80]
 stp x12,x13,[sp,#96]
 stp x14,x15,[sp,#112]
 stp x16,x17,[sp,#128]
 stp x18,x19,[sp,#144]
 stp x20,x21,[sp,#160]
 stp x22,x23,[sp,#176]
 stp x24,x25,[sp,#192]
 stp x26,x27,[sp,#208]
 stp x28,x29,[sp,#224]
 str x30,[sp,#240]
 mov x0,sp
 mrs x1,esr_el1
 bl trap
 ldp x0,x1,[sp,#0]
 ldp x2,x3,[sp,#16]
 ldp x4,x5,[sp,#32]
 ldp x6,x7,[sp,#48]
 ldp x8,x9,[sp,#64]
 ldp x10,x11,[sp,#80]
 ldp x12,x13,[sp,#96]
 ldp x14,x15,[sp,#112]
 ldp x16,x17,[sp,#128]
 ldp x18,x19,[sp,#144]
 ldp x20,x21,[sp,#160]
 ldp x22,x23,[sp,#176]
 ldp x24,x25,[sp,#192]
 ldp x26,x27,[sp,#208]
 ldp x28,x29,[sp,#224]
 ldr x30,[sp,#240]
 add sp,sp,#256
 eret

// Ordinary AArch64 Linux syscall sequence. All data is in a single user page.
.section .probe,"ax"
 mov x19,sp
 sub x19,x19,#4096
 mov x8,#172 // getpid
 svc #0
 cmp x0,#0
 b.le bad
 mov x0,x19
 mov x8,#160 // uname
 svc #0
 cbnz x0,bad
 ldr w1,[x19]
 mov w2,#0x694c
 movk w2,#0x756e,lsl #16
 cmp w1,w2
 b.ne bad
 mov x0,#1  // outside user memory
 svc #0
 cmn x0,#14
 b.ne bad
 mov x8,#221 // execve is intentionally absent
 svc #0
 cmn x0,#38
 b.ne bad
 mov x0,#0
 b done
bad:
 mov x0,#1
done:
 mov x8,#93
 svc #0
 b .
