// SPDX-License-Identifier: GPL-2.0-only
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
extern long linxnu_smoke(void *,unsigned long,void (*)(const char *,int),
                         unsigned long long (*)(void));
static void output(const char *s,int n) {
    if (n>0) fwrite(s,1,(size_t)n,stderr);
}
static unsigned long long now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC,&t)) abort();
    return 1000000000ull*t.tv_sec+t.tv_nsec;
}
int main(void) {
    size_t n=96ul<<20;
    void *arena=calloc(1,n);
    if (!arena) return 1;
    long switches=linxnu_smoke(arena,n,output,now);
    free(arena);
    if (switches<=0) return 2;
    printf("PASS native unprivileged LKL, %ld switches\n",switches);
    return 0;
}
