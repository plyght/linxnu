// SPDX-License-Identifier: GPL-2.0-only
// Standalone fixed-address Linux ELF. No libc or custom system calls.
#ifndef LINUX_CALL
#define LINUX_CALL svc #0
#endif
.global _start
_start:
 sub sp,sp,#1024
 mov x19,sp
 // Exercise a leaf syscall followed by RET, with live flags and registers.
 mov x1,#231
 mov x17,#802
 cmp x1,#231
 bl pid_leaf
 b.ne bad
 cmp x1,#231
 b.ne bad
 cmp x17,#802
 b.ne bad
 cmp x0,#0
 b.le bad
 mov x0,x19
 mov x8,#160 // uname
 LINUX_CALL
 cbnz x0,bad
 ldr w1,[x19]
 mov w2,#0x694c
 movk w2,#0x756e,lsl #16
 cmp w1,w2
 b.ne bad
 mov x0,#1
 LINUX_CALL
 cmn x0,#14
 b.ne bad
 mov x8,#221 // execve intentionally unavailable
 LINUX_CALL
 cmn x0,#38
 b.ne bad
 mov x0,#-100
 adr x1,path
 mov x2,#194 // O_CREAT | O_EXCL | O_RDWR
 mov x3,#384 // 0600
 mov x8,#56
 LINUX_CALL
 cmp x0,#0
 b.lt bad
 mov x20,x0
 adr x1,message
 mov x2,#8
 mov x8,#64
 LINUX_CALL
 cmp x0,#8
 b.ne bad
 mov x0,x20
 mov x1,#0
 mov x2,#0
 mov x8,#62
 LINUX_CALL
 cbnz x0,bad
 mov x0,x20
 mov x1,x19
 mov x2,#8
 mov x8,#63
 LINUX_CALL
 cmp x0,#8
 b.ne bad
 ldr x1,[x19]
 ldr x2,message
 cmp x1,x2
 b.ne bad
 mov x0,x20
 mov x8,#57
 LINUX_CALL
 cbnz x0,bad
 mov x0,#-100
 adr x1,path
 mov x2,#0
 mov x8,#35
 LINUX_CALL
 cbnz x0,bad
 mov x0,#0
 b done
bad:
 mov x0,#1
done:
 mov x8,#93
 LINUX_CALL
 b .
pid_leaf:
 mov x8,#172 // getpid
 LINUX_CALL
 ret
.balign 8
message: .ascii "linxnu!\n"
path: .asciz "linxnu.probe"
