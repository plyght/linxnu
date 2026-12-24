// SPDX-License-Identifier: GPL-2.0-only
// Assemble the same trusted fixture with explicit calls into LKL.
// This is a build-time choice. Never execute the Linux SVC on Darwin.
.text
#define _start fixture_body
#define LINUX_CALL bl .Lservice
#include "../lab/probe.S"
.global fixture_end
fixture_end:
.balign 8
.Lservice:
    cmp x8,#93
    b.eq .Lexit
    // Save the registers used by this fixture. No general syscall ABI.
    sub sp,sp,#96
    stp x0,x1,[sp]
    stp x2,x3,[sp,#16]
    stp x8,x30,[sp,#64]
    mov x0,sp
    add x1,sp,#96
    bl fixture_service
    ldp x8,x30,[sp,#64]
    add sp,sp,#96
    ret
.Lexit:
    // Fixture exit status in x0. Return to the caller, never exit Darwin.
    add sp,sp,#1024
    ldp x19,x20,[sp,#16]
    ldp x29,x30,[sp],#32
    ret
.global run_fixture
run_fixture:
    stp x29,x30,[sp,#-32]!
    mov x29,sp
    stp x19,x20,[sp,#16]
    b fixture_body
