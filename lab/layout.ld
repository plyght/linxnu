ENTRY(_start)
SECTIONS {
  . = 0x40080000;
  .text : { KEEP(*(.start)) *(.text .text.*) }
  . = ALIGN(16384);
  user_rx = .;
  .probe : { *(.probe) }
  . = ALIGN(16384);
  . = ALIGN(65536);
  user_rw = .;
  .result (NOLOAD) : { . += 16384; }
  kernel_rw = .;
  .data : { *(.init.data*) *(.data*) *(.rodata*) *(.got*) *(.notes) }
  .bss (NOLOAD) : { *(.bss*) *(COMMON) . = ALIGN(16384); . += 131072; stack_top = .; }
  ASSERT(. <= 0x42000000, "EL1 image exceeds first RAM block")
  /DISCARD/ : { *(.comment) *(.eh_frame*) }
}
