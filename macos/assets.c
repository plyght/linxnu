#include "port.h"
#include <stdint.h>
#include <string.h>

extern const unsigned char assets[] __asm__("_lx_assets");
extern const unsigned char assets_end[] __asm__("_lx_assets_end");

static int directory(syscall_fn call, const char *path) {
    long args[6] = {-100, (long)path, 0755};
    long rc = call(34, args);
    if (!rc) return 0;
    if (rc != -17) return -1;
    unsigned char stat[128] = {0};
    long probe[6] = {-100, (long)path, (long)stat, 0x100};
    if (call(79, probe)) return -1;
    unsigned mode;
    memcpy(&mode, stat + 16, sizeof mode);
    return (mode & 0170000) == 0040000 ? 0 : -1;
}

static int install(syscall_fn call, const char *path, const unsigned char *data, unsigned size) {
    long args[6] = {-100, (long)path, 0301, 0444};
    long fd = call(56, args);
    if (fd < 0) return -1;
    while (size) {
        long n = size < 16384 ? size : 16384;
        long write_args[6] = {fd, (long)data, n};
        long used = call(64, write_args);
        if (used <= 0 || used > n) break;
        data += used;
        size -= (unsigned)used;
    }
    long close_args[6] = {fd};
    return call(57, close_args) || size ? -1 : 0;
}

int desktop_assets(syscall_fn call) {
    uintptr_t limit = (uintptr_t)assets_end;
    uintptr_t start = (uintptr_t)assets;
    if (!call || limit <= start || limit - start > 4 << 20) return -1;
    size_t remaining = limit - start;
    const unsigned char *data = assets;
    while (remaining) {
        if (remaining < 6) return -1;
        uint16_t n;
        uint32_t size;
        memcpy(&n, data, 2);
        memcpy(&size, data + 2, 4);
        data += 6;
        remaining -= 6;
        if (n < 3 || n > 96 || n > remaining || size > remaining - n || size > 1 << 20)
            return -1;
        const char *path = (const char *)data;
        if (*path != '/' || path[n - 1] || strlen(path) + 1 != n ||
            strstr(path, "//") || strstr(path, "/.") || path[n - 2] == '/') return -1;
        if (size ? install(call, path, data + n, size) : directory(call, path)) return -1;
        data += n + size;
        remaining -= n + size;
    }
    return 0;
}
