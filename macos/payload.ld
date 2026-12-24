SECTIONS {
  . = 0x10000;
  .text : { *(.text .text.*) }
  . = ALIGN(65536);
  .data : { *(.init.data*) *(.data*) *(.rodata*) *(.got*) *(.notes) *(__param) *(__ex_table) *(__ksymtab*) *(__kcrctab*) *(__modver) *(.pci_fixup) *(.bss*) *(COMMON) }
  /DISCARD/ : { *(.comment) *(.eh_frame*) *(.debug*) }
}
