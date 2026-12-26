#pragma once

#include "port.h"
#include <stddef.h>

enum {
    SESSION_MAX = 256, SESSION_IO = 32768, SESSION_PATH = 4096,
    SESSION_PEERS = 64, SESSION_ARGS = 512, SESSION_BYTES = 131072
};
typedef unsigned long slot;
enum session_io { SESSION_SCRIPT, SESSION_CONSOLE, SESSION_STREAM };
struct packet {
    slot nr, arg[5], size;
    unsigned char bytes[SESSION_IO];
};
#ifdef BUNDLE
enum { BUNDLE_LIMIT = 256 };
struct program {
    slot count, entry, begin, end, objects[BUNDLE_LIMIT];
};
struct source {
    slot offset, size;
    char path[80];
};
struct dependency {
    slot program;
    struct source file;
};
extern const slot bundle_extra_count __asm__("_bundle_extra_count");
extern const struct dependency bundle_extras[] __asm__("_bundle_extras");
extern const slot bundle_count __asm__("_bundle_count");
extern const struct program bundle_programs[] __asm__("_bundle_programs");
extern const struct source bundle_files[] __asm__("_bundle_files");
extern const unsigned char bundle_blob[] __asm__("_bundle_blob");
extern const slot glibc_count __asm__("_glibc_count");
void session_code(slot, slot);
#endif
struct launch {
#ifdef BUNDLE
    slot program;
#endif
    unsigned argc, envc;
    size_t used;
    size_t offsets[SESSION_ARGS];
    char data[SESSION_BYTES];
};
typedef int (*range_fn)(slot, slot, int);

int session_server(syscall_fn, int (*)(int));
long session_exchange(int, struct packet *, int);
int session_begin(int, enum session_io, range_fn);
long session_call(const slot *);
const struct launch *session_args(void);
