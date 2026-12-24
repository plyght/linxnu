ENTRY(_start)
SECTIONS {
  . = 0x40080000;
  .text : { KEEP(*(.start)) *(.text .text.*) }
  . = ALIGN(16384);
  kernel_rw = ALIGN(65536);
  . = kernel_rw;
  user_rx = 0x41000000;
  user_rw = user_rx + 16384;
  .data : { *(.init.data*) *(.rodata*) *lkl.o(.data .data..ro_after_init) *(.data*) *(.got*) *(.notes) }
  .bss (NOLOAD) : { *(.bss*) *(COMMON) . = ALIGN(16384); . += 131072; stack_top = .; }
  ASSERT(. <= user_rx, "EL1 image exceeds probe base address")
  /DISCARD/ : { *(.comment) *(.eh_frame*) }
}
