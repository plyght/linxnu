#pragma once

#include "port.h"
#include <stddef.h>

enum {
    SESSION_MAX = 256, SESSION_IO = 32768, SESSION_PATH = 4096,
    SESSION_PEERS = 64, SESSION_ARGS = 512, SESSION_BYTES = 131072
};
typedef unsigned long slot;
struct packet {
    slot nr, arg[5], size;
    unsigned char bytes[SESSION_IO];
};
struct launch {
    unsigned argc, envc;
    size_t used;
    size_t offsets[SESSION_ARGS];
    char data[SESSION_BYTES];
};
typedef int (*range_fn)(slot, slot, int);

int session_server(syscall_fn, int (*)(int));
long session_exchange(int, struct packet *, int);
int session_begin(int, int, range_fn);
long session_call(const slot *);
const struct launch *session_args(void);
