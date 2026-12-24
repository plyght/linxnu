// SPDX-License-Identifier: GPL-2.0-only
// Assemble only the known program. Each Linux SVC becomes a direct branch
// to its own stub. A BL in the body would overwrite a live return address.
.text
.macro call_site
    b .Lsite\@
.Lresume\@:
    .subsection 1
.Lsite\@:
    str x30,[sp,#-16]!
    bl .Lservice
    ldr x30,[sp],#16
    b .Lresume\@
    .previous
.endm
#define _start fixture_body
#define LINUX_CALL call_site
#include "../lab/probe.S"
.global fixture_end
fixture_end:
.balign 8
.subsection 1
.Lservice:
    // Preserve integer state and flags. This fixture uses neither SIMD
    // nor Darwin's reserved x18. SP points below a 16-byte stub frame.
    sub sp,sp,#160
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
    cmp x8,#93
    b.eq .Lexit
    mov x0,sp
    add x1,sp,#176
    bl fixture_service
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
    add sp,sp,#160
    ret
.Lexit:
    // Exit returns the status in x0. Drop both adapter frames and the
    // program's known 1024-byte scratch area before returning to C.
    add sp,sp,#1200
    ldp x19,x20,[sp,#16]
    ldp x29,x30,[sp],#32
    ret
.global run_fixture
run_fixture:
    stp x29,x30,[sp,#-32]!
    mov x29,sp
    stp x19,x20,[sp,#16]
    b fixture_body
