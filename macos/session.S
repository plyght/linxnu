.data
.p2align 4
.globl _session_elf
_session_elf:
#ifdef LINXNU_ROOT
.incbin "build/roots/busybox"
#else
.incbin "build/distro/busybox"
#endif
.globl _session_elf_end
_session_elf_end:
#ifdef LINXNU_ROOT
.p2align 4
.globl _session_loader
_session_loader:
.incbin "build/roots/musl"
.globl _session_loader_end
_session_loader_end:
#endif
