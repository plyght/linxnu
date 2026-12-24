ENTRY(_start)
PHDRS { code PT_LOAD FLAGS(5); }
SECTIONS {
  . = 0x41000000;
  .text : { *(.text*) } :code
  /DISCARD/ : { *(.note*) *(.comment) }
}
