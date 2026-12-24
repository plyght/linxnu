ENTRY(cold)
SECTIONS {
    . = base + 0x210000;
    .root (NOLOAD) : { *(.root) }
    ASSERT(SIZEOF(.root) == 16384, "unexpected translation root")
    . = base + 0x280000;
    .text : { KEEP(*(.start)) *(.text .text.*) }
    . = ALIGN(65536);
    kernel_rw = .;
    .data : { *(.init.data*) *(.rodata*) *lkl.o(.data .data..ro_after_init) *(.data*) *(.got*) *(.notes) *(__param) }
    .bss (NOLOAD) : {
        *(.bss*) *(COMMON)
        . = ALIGN(16384);
        . += 131072;
        control_top = .;
        . += 131072;
        worker_top = .;
    }
    ASSERT(. <= base + 0x2000000, "peer image too large")
    /DISCARD/ : { *(.comment) *(.eh_frame*) }
}
