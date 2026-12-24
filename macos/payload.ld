SECTIONS {
  . = 0x10000;
  .text : { *(.text .text.*) }
  . = ALIGN(65536);
  .data : { *(.init.data*) *(.rodata*) *lkl.o(.data .data..ro_after_init) *(.data*) *(.got*) *(.notes) *(__param) *(__ex_table) *(__ksymtab*) *(__kcrctab*) *(__modver) *(.pci_fixup) *(.bss*) *(COMMON) }
  /DISCARD/ : { *(.comment) *(.eh_frame*) *(.debug*) }
}
