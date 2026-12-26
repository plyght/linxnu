#include "port.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum {
    OPENAT = 56, CLOSE = 57, PREAD = 67, STATX = 291, OPENAT2 = 437, CWD = -100,
    DIRECTORY = 0200000, NONBLOCK = 04000, NO_XDEV = 1, NO_MAGICLINKS = 2, IN_ROOT = 16,
    EMPTY_PATH = 0x1000, BASIC = 0x7ff, MAX_FILE = 32 << 20, MAX_TOTAL = 512 << 20
};

static unsigned long long now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return 1000000000ull * t.tv_sec + t.tv_nsec;
}

static void quiet(const char *message, int n) {
    (void)message;
    (void)n;
}

static int valid_path(const char *path) {
    if (strncmp(path, "/usr/bin/", 9) && strncmp(path, "/usr/lib/", 9) &&
        strncmp(path, "/lib/", 5) && strcmp(path, "/bin/sh")) return 0;
    const char *p = path;
    while (*p == '/') {
        ++p;
        size_t n = strspn(p, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.+-_");
        if (!n || n > 63 || *p == '.') return 0;
        p += n;
    }
    return !*p;
}

static int reply(syscall_fn invoke, long fd, uint64_t *available, int program) {
    uint8_t info[256] = {0};
    int64_t size = fd;
    if (fd >= 0) {
        long query[6] = {fd, (long)"", EMPTY_PATH, BASIC, (long)info};
        if (invoke(STATX, query)) return -1;
        uint16_t mode;
        memcpy(&mode, info + 28, sizeof mode);
        memcpy(&size, info + 40, sizeof size);
        if ((mode & 0170000) != 0100000 || (mode & 06000) || (program && !(mode & 0111)) || size < 64 ||
            size > MAX_FILE || (uint64_t)size > *available) size = -13;
        if (size > 0) {
            uint8_t header[20];
            long args[6] = {fd, (long)header, sizeof header};
            if (invoke(PREAD, args) != sizeof header || memcmp(header, "\177ELF\2\1\1", 7) ||
                memcmp(header + 16, "\3\0\267\0", 4)) size = -8;
        }
    }
    if (fwrite(&size, 1, sizeof size, stdout) != sizeof size) return -1;
    static uint8_t data[65536];
    for (long pos = 0; pos < size;) {
        size_t n = (size_t)(size - pos);
        if (n > sizeof data) n = sizeof data;
        long read_args[6] = {fd, (long)data, (long)n, pos};
        if (invoke(PREAD, read_args) != (long)n || fwrite(data, 1, n, stdout) != n) return -1;
        pos += (long)n;
        *available -= n;
    }
    return fflush(stdout);
}

static int inspect_root(linux_uname_fn identity, service_fn dispatch, syscall_fn invoke) {
    (void)identity;
    (void)dispatch;
    long dir[6] = {CWD, (long)".", DIRECTORY};
    long root = invoke(OPENAT, dir);
    if (root < 0) return -1;
    int result = -1;
    uint64_t available = MAX_TOTAL;
    for (size_t i = 0; i < 4096; ++i) {
        char path[256];
        uint16_t length;
        if (fread(&length, 1, sizeof length, stdin) != sizeof length) break;
        if (!length) {
            result = 0;
            break;
        }
        if (length >= sizeof path || fread(path, 1, length, stdin) != length ||
            memchr(path, 0, length)) break;
        path[length] = 0;
        if (!valid_path(path)) break;
        long how[3] = {NONBLOCK, 0, IN_ROOT | NO_XDEV | NO_MAGICLINKS};
        long open_args[6] = {root, (long)path, (long)how, sizeof how};
        long fd = invoke(OPENAT2, open_args);
        int failed = reply(invoke, fd, &available, !strncmp(path, "/usr/bin/", 9) || !strcmp(path, "/bin/sh"));
        long close_args[6] = {fd};
        if (fd >= 0 && invoke(CLOSE, close_args)) break;
        if (failed) break;
    }
    long close_root[6] = {root};
    return invoke(CLOSE, close_root) ? -1 : result;
}

int main(void) {
    size_t size = 96ul << 20;
    void *arena = calloc(1, size);
    if (!arena) return 125;
    long result = linxnu_run(arena, size, quiet, now, inspect_root);
    free(arena);
    return result > 0 ? 0 : 125;
}
