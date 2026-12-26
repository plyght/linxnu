#pragma once

typedef int (*thread_range)(unsigned long, unsigned long, int);
typedef long (*thread_call)(const unsigned long *);

struct thread_stats {
    unsigned long waits, wakes, moves, timeouts, races, clones, clone3s, cleared;
};

long thread_run(unsigned long *, thread_range, thread_call, int, struct thread_stats *);
int thread_concurrent(void);
#ifdef BUNDLE
unsigned long thread_call_site(const unsigned long *);
#endif
#ifdef LINXNU_CLIENT_EGL
void thread_exec_mask(unsigned long *, int);
#endif

#ifdef LINXNU_THREADS
#include <poll.h>
#include <sys/types.h>

enum thread_resource { THREAD_MEMINFO, THREAD_UPTIME, THREAD_RESOURCES };
#ifdef LINXNU_DESKTOP_COMMANDS
enum { THREAD_POLL_LIMIT = 512 };
#else
enum { THREAD_POLL_LIMIT = 256 };
#endif
int thread_resource_read(enum thread_resource, char *, size_t);
void thread_interrupt_io(int);
long thread_interrupt_handler(int, unsigned long);
long thread_interrupt_masked(int, unsigned long, unsigned long);
int thread_poll(struct pollfd *, nfds_t, int);
ssize_t thread_stream(int, int, unsigned char *, size_t);
#endif
