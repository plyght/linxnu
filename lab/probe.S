// SPDX-License-Identifier: GPL-2.0-only
// Standalone fixed-address Linux ELF. No libc or custom system calls.
.global _start
_start:
 sub sp,sp,#1024
 mov x19,sp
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
 mov x0,#1
 svc #0
 cmn x0,#14
 b.ne bad
 mov x8,#221 // execve intentionally unavailable
 svc #0
 cmn x0,#38
 b.ne bad
 mov x0,#-100
 adr x1,path
 mov x2,#194 // O_CREAT | O_EXCL | O_RDWR
 mov x3,#384 // 0600
 mov x8,#56
 svc #0
 cmp x0,#0
 b.lt bad
 mov x20,x0
 adr x1,message
 mov x2,#8
 mov x8,#64
 svc #0
 cmp x0,#8
 b.ne bad
 mov x0,x20
 mov x1,#0
 mov x2,#0
 mov x8,#62
 svc #0
 cbnz x0,bad
 mov x0,x20
 mov x1,x19
 mov x2,#8
 mov x8,#63
 svc #0
 cmp x0,#8
 b.ne bad
 ldr x1,[x19]
 ldr x2,message
 cmp x1,x2
 b.ne bad
 mov x0,x20
 mov x8,#57
 svc #0
 cbnz x0,bad
 mov x0,#-100
 adr x1,path
 mov x2,#0
 mov x8,#35
 svc #0
 cbnz x0,bad
 mov x0,#0
 b done
bad:
 mov x0,#1
done:
 mov x8,#93
 svc #0
 b .
.balign 8
message: .ascii "linxnu!\n"
path: .asciz "linxnu.probe"
