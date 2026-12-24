#include "port.h"
#include <stdint.h>
#include <stdio.h>

extern const unsigned char sample_start[] __asm__("_sample_start");
extern const unsigned char sample_end[] __asm__("_sample_end");
extern long linxnu_ext4(void *, unsigned long, void (*)(const char *, int),
                        unsigned long long (*)(void), const unsigned char *,
                        unsigned long, exercise_fn) __asm__("_linxnu_ext4");

long linxnu_run(void *arena, unsigned long bytes, void (*output)(const char *, int),
                unsigned long long (*now)(void), exercise_fn exercise) {
    size_t length = (uintptr_t)sample_end - (uintptr_t)sample_start;
    long result = linxnu_ext4(arena, bytes, output, now, sample_start, length, exercise);
    if (result > 0)
        fprintf(stderr, "PASS ext4 read-only session, unmounted and 16 MiB unchanged, %ld switches\n", result);
    return result;
}
