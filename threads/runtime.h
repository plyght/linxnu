#pragma once

typedef int (*thread_range)(unsigned long, unsigned long, int);
typedef long (*thread_call)(const unsigned long *);

struct thread_stats {
    unsigned long waits, wakes, moves, timeouts, races, clones, clone3s, cleared;
};

long thread_run(unsigned long *, thread_range, thread_call, int, struct thread_stats *);
int thread_concurrent(void);
