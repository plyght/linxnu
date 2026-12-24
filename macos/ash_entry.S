.text
.p2align 4
.globl _enter_ash
_enter_ash:
    sub sp,sp,#176
    stp x19,x20,[sp]
    stp x21,x22,[sp,#16]
    stp x23,x24,[sp,#32]
    stp x25,x26,[sp,#48]
    stp x27,x28,[sp,#64]
    stp x29,x30,[sp,#80]
    stp d8,d9,[sp,#96]
    stp d10,d11,[sp,#112]
    stp d12,d13,[sp,#128]
    stp d14,d15,[sp,#144]
    mrs x9,fpcr
    mrs x10,fpsr
    stp x9,x10,[sp,#160]
    mov x9,sp
#ifdef __APPLE__
    adrp x10,Lhost_sp@PAGE
    str x9,[x10,Lhost_sp@PAGEOFF]
#else
    adrp x10,Lhost_sp
    str x9,[x10,:lo12:Lhost_sp]
#endif
    mov sp,x0
    mov x0,#0
    b _ash_start

.globl _ash_service
_ash_service:
    sub sp,sp,#688
    stp x0,x1,[sp]
    stp x2,x3,[sp,#16]
    stp x4,x5,[sp,#32]
    stp x6,x7,[sp,#48]
    stp x8,x9,[sp,#64]
    stp x10,x11,[sp,#80]
    stp x12,x13,[sp,#96]
    stp x14,x15,[sp,#112]
    stp x16,x17,[sp,#128]
    mrs x9,nzcv
    stp x9,x30,[sp,#144]
    mrs x9,fpcr
    mrs x10,fpsr
    stp x9,x10,[sp,#160]
    cmp x8,#93
    b.eq Lexit
    cmp x8,#94
    b.eq Lexit
    stp q0,q1,[sp,#176]
    stp q2,q3,[sp,#208]
    stp q4,q5,[sp,#240]
    stp q6,q7,[sp,#272]
    stp q8,q9,[sp,#304]
    stp q10,q11,[sp,#336]
    stp q12,q13,[sp,#368]
    stp q14,q15,[sp,#400]
    stp q16,q17,[sp,#432]
    stp q18,q19,[sp,#464]
    stp q20,q21,[sp,#496]
    stp q22,q23,[sp,#528]
    stp q24,q25,[sp,#560]
    stp q26,q27,[sp,#592]
    stp q28,q29,[sp,#624]
    stp q30,q31,[sp,#656]
    mov x0,sp
#ifdef SESSION
#ifdef __APPLE__
    adrp x10,Lhost_sp@PAGE
    ldr x9,[x10,Lhost_sp@PAGEOFF]
#else
    adrp x10,Lhost_sp
    ldr x9,[x10,:lo12:Lhost_sp]
#endif
    mov sp,x9
    str x0,[sp,#-16]!
#endif
    bl _ash_syscall
#ifdef SESSION
    ldr x9,[sp],#16
    mov sp,x9
    mov x9,#0x8000000000000000
    cmp x9,x0
    b.eq Lexit
    ldr x9,[sp,#64]
    cmp x9,#133
    b.ne Lresume_call
    cmp x0,#1
    b.le Lresume_call
    mov x9,x0
    mov x0,#17
    blr x9
    mov x0,#-4
Lresume_call:
#endif
    ldp q0,q1,[sp,#176]
    ldp q2,q3,[sp,#208]
    ldp q4,q5,[sp,#240]
    ldp q6,q7,[sp,#272]
    ldp q8,q9,[sp,#304]
    ldp q10,q11,[sp,#336]
    ldp q12,q13,[sp,#368]
    ldp q14,q15,[sp,#400]
    ldp q16,q17,[sp,#432]
    ldp q18,q19,[sp,#464]
    ldp q20,q21,[sp,#496]
    ldp q22,q23,[sp,#528]
    ldp q24,q25,[sp,#560]
    ldp q26,q27,[sp,#592]
    ldp q28,q29,[sp,#624]
    ldp q30,q31,[sp,#656]
    ldp x9,x10,[sp,#160]
    msr fpcr,x9
    msr fpsr,x10
    ldp x9,x30,[sp,#144]
    msr nzcv,x9
    ldr x1,[sp,#8]
    ldp x2,x3,[sp,#16]
    ldp x4,x5,[sp,#32]
    ldp x6,x7,[sp,#48]
    ldp x8,x9,[sp,#64]
    ldp x10,x11,[sp,#80]
    ldp x12,x13,[sp,#96]
    ldp x14,x15,[sp,#112]
    ldp x16,x17,[sp,#128]
    add sp,sp,#688
    ret

Lexit:
#ifdef __APPLE__
    adrp x10,Lhost_sp@PAGE
    ldr x9,[x10,Lhost_sp@PAGEOFF]
#else
    adrp x10,Lhost_sp
    ldr x9,[x10,:lo12:Lhost_sp]
#endif
    mov sp,x9
    ldp x9,x10,[sp,#160]
    msr fpcr,x9
    msr fpsr,x10
    ldp x19,x20,[sp]
    ldp x21,x22,[sp,#16]
    ldp x23,x24,[sp,#32]
    ldp x25,x26,[sp,#48]
    ldp x27,x28,[sp,#64]
    ldp x29,x30,[sp,#80]
    ldp d8,d9,[sp,#96]
    ldp d10,d11,[sp,#112]
    ldp d12,d13,[sp,#128]
    ldp d14,d15,[sp,#144]
    add sp,sp,#176
    ret
.data
.p2align 3
Lhost_sp:
    .quad 0
