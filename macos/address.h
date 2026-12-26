#pragma once

int memory_valid(unsigned long address, unsigned long length, int writing);
unsigned long memory_capacity(void);
long memory_file(unsigned long length);
long memory_call(const unsigned long *registers);
void memory_reset(void);
