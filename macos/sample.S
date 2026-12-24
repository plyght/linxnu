#ifdef __APPLE__
.section __TEXT,__const
#else
.section .rodata.sample,"a",%progbits
#endif
.p2align 14
.globl _sample_start
.globl _sample_end
_sample_start:
.incbin "build/sample.ext4"
_sample_end:
.if (_sample_end - _sample_start) != 16777216
.error "Expected a 16 MiB ext4 sample"
.endif
