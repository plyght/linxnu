#include "port.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum {
    CWD = -100, OPENAT2 = 437, DIRECTORY = 0200000, NONBLOCK = 04000, NO_XDEV = 1,
    NO_SYMLINKS = 4, CHUNK = 65536, DIGEST_SIZE = 32,
    NO_SUID = 2, NO_DEV = 4, NO_EXEC = 8, NO_ATIME = 1024
};

struct entry {
    uint64_t length;
    char path[96];
};

extern const struct entry entries[] __asm__("_lx_root_entries");
extern const unsigned char hashes[] __asm__("_lx_root_hashes");
extern const unsigned char end[] __asm__("_lx_root_end");
extern void digest(const unsigned char *, size_t, unsigned char *) __asm__("_linxnu_root_digest");

static long one(syscall_fn call, long nr, long a) {
    long args[6] = {a};
    return call(nr, args);
}

static long open_guest(syscall_fn call, const char *name, unsigned long flags) {
    unsigned long how[3] = {flags, 0, NO_SYMLINKS | NO_XDEV};
    long args[6] = {CWD, (long)name, (long)how, sizeof how};
    return call(OPENAT2, args);
}

static int verify(syscall_fn call, const struct entry *entry, const unsigned char *expected,
                  unsigned char *data) {
    long fd = open_guest(call, entry->path, NONBLOCK);
    if (fd < 0) return -1;
    uint64_t stat[16] = {0};
    long args[6] = {fd, (long)stat};
    int status = call(80, args) || (stat[2] & 0170000) != 0100000 || stat[6] != entry->length;
    for (uint64_t used = 0; !status && used < entry->length;) {
        long n = (long)(entry->length - used);
        if (n > CHUNK) n = CHUNK;
        long read_args[6] = {fd, (long)data, n};
        if (call(63, read_args) != n) {
            status = -1;
            break;
        }
        unsigned char sum[DIGEST_SIZE];
        digest(data, (size_t)n, sum);
        status = memcmp(sum, expected, sizeof sum);
        expected += sizeof sum;
        used += (uint64_t)n;
    }
    return one(call, 57, fd) || status ? -1 : 0;
}

static int prepare(syscall_fn call) {
    uintptr_t bytes = (uintptr_t)hashes - (uintptr_t)entries;
    size_t count = bytes / sizeof *entries;
    if (bytes % sizeof *entries || count != 97 || (uintptr_t)end <= (uintptr_t)hashes) return -1;
    const unsigned char *expected = hashes;
    unsigned char *data = malloc(CHUNK);
    if (!data) return -1;
    size_t i = 0;
    for (; i < count; ++i) {
        const struct entry *entry = &entries[i];
        if (!entry->length || entry->length > 32u << 20 || *entry->path != '/' ||
            !memchr(entry->path, 0, sizeof entry->path)) break;
        size_t size = (size_t)((entry->length + CHUNK - 1) / CHUNK) * DIGEST_SIZE;
        if (size > (uintptr_t)end - (uintptr_t)expected || verify(call, entry, expected, data)) break;
        expected += size;
    }
    free(data);
    if (i != count || (uintptr_t)expected != (uintptr_t)end) {
        fprintf(stderr, "Linux graphical root verification failed at entry %zu\n", i);
        return -1;
    }
    long dir = open_guest(call, "/etc/xdg/niri", DIRECTORY);
    if (dir < 0) return -1;
    long rc = one(call, 50, dir);
    if (one(call, 57, dir) || rc) return -1;
    fprintf(stderr, "Verified %zu Niri files on read-only Linux root\n", count);
    return 0;
}

static int run_desktop(linux_uname_fn identity, service_fn service, syscall_fn call, exercise_fn execute) {
    long fd = open_guest(call, "/tmp", DIRECTORY);
    if (fd < 0 || one(call, 57, fd)) return -1;
    long mount[6] = {(long)"ramfs", (long)"/tmp", (long)"ramfs", NO_SUID | NO_DEV | NO_EXEC | NO_ATIME};
    if (call(40, mount)) return -1;
    long mode[6] = {CWD, (long)"/tmp", 01777};
    long cache[6] = {CWD, (long)"/tmp/fontconfig", 0700};
    int result = -1;
    if (!call(53, mode) && !call(34, cache)) result = execute(identity, service, call);
    return one(call, 39, (long)"/tmp") ? -1 : result;
}

int desktop_root(linux_uname_fn identity, service_fn service, syscall_fn call, exercise_fn execute) {
    long saved = open_guest(call, "/", DIRECTORY);
    if (saved < 0) return -1;
    int result = -1;
    if (!one(call, 51, (long)".")) {
        if (!one(call, 49, (long)"/") && !prepare(call)) result = run_desktop(identity, service, call, execute);
        if (one(call, 50, saved) || one(call, 51, (long)".") || one(call, 49, (long)"/")) result = -1;
    }
    if (one(call, 57, saved)) result = -1;
    return result;
}
