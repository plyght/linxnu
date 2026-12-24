#pragma once

int memory_valid(unsigned long address, unsigned long length, int writing);
long memory_call(const unsigned long *registers);
void memory_reset(void);
