#include "host.h"

enum { LIMIT = 64, CAP = 4096, INPUT = -1, OUTPUT = -2, ERROR = -3 };
static int slots[LIMIT] = {INPUT, OUTPUT, ERROR};
static unsigned char cloexec[LIMIT];

static long invoke(word nr, word a, word b, word c, word d) {
    long args[] = {a, b, c, d, 0, 0};
    return lkl_syscall(nr, args);
}

static long release(word i) {
    int prev = slots[i];
    slots[i] = 0;
    cloexec[i] = 0;
    return prev > 0 ? invoke(57, prev - 1, 0, 0, 0) : 0;
}

static long duplicate(int source, word index, int exact, int close_on_exec) {
    if (index >= LIMIT) return exact ? -9 : -22;
    if (!exact) {
        while (index < LIMIT && slots[index]) ++index;
        if (index == LIMIT) return -24;
    }
    if (source > 0) {
        long fd = invoke(23, source - 1, 0, 0, 0);
        if (fd < 0) return fd;
        source = fd + 1;
    }
    if (slots[index]) release(index);
    slots[index] = source;
    cloexec[index] = close_on_exec;
    return index;
}

static int prefix(const char *path, const char *directory) {
    while (*directory) if (*path++ != *directory++) return 0;
    return 1;
}

static int resource_path(const char *path) {
    if (!prefix(path, "/usr/share/") && !prefix(path, "/etc/fonts/")) return 0;
    for (word i = 1; path[i]; ++i)
        if (path[i - 1] == '/' && (path[i] == '.' || path[i] == '/')) return 0;
    return 1;
}

static long open_file(const char *path, word flags, word mode, int close_on_exec) {
    word dst = 0;
    while (dst < LIMIT && slots[dst]) ++dst;
    if (dst == LIMIT) return -24;
    long fd = invoke(56, -100, (word)path, flags, mode & 0777);
    if (fd < 0) return fd;
    slots[dst] = fd + 1;
    cloexec[dst] = close_on_exec;
    return dst;
}

static long file_at(const word *r, int (*valid)(word, word, int)) {
    if ((int)r[0] != -100) return -9;
    char path[128];
    for (word i = 0; i < sizeof path; ++i) {
        if (r[1] + i < r[1] || !valid(r[1] + i, 1, 0)) return -14;
        char c = *(const char *)(r[1] + i);
        path[i] = c;
        if (c == 0) {
            word start = i >= 2 && path[0] == '.' && path[1] == '/' ? 2 : 0;
            word length = i - start;
            if (!length || (path[start] == '.' && (length == 1 ||
                (length == 2 && path[start + 1] == '.')))) return -13;
            word flags = r[2] & 0x7ff;
            if (path[0] == '/') {
                if (r[8] != 56 || !resource_path(path) ||
                    (r[2] & ~(word)(04000 | 040000 | 0100000 | 0400000 | 02000000))) return -13;
                flags = (r[2] & (04000 | 02000000)) | ((r[2] & (040000 | 0100000)) << 2) |
                        ((r[2] & 0400000) >> 2);
            } else {
                if (r[8] == 35) return r[2] ? -22 : invoke(35, -100, (word)path, 0, 0);
                if (r[2] & ~(word)(3 | 64 | 128 | 512 | 1024 | 0400000 | 02000000)) return -22;
            }
            return open_file(path, flags, r[3], !!(r[2] & 02000000));
        }
        if ((c == '/' && path[0] != '/' && !(i == 1 && path[0] == '.')) || c < 32 || c > 126) return -13;
    }
    return -36;
}

static long memory_file(word address, word flags, int (*valid)(word, word, int)) {
    if (flags & ~3ul) return -22;
    char name[250];
    for (word i = 0; i < sizeof name; ++i) {
        if (address + i < address || !valid(address + i, 1, 0)) return -14;
        name[i] = *(const char *)(address + i);
        if (name[i]) continue;
        word dst = 0;
        while (dst < LIMIT && slots[dst]) ++dst;
        if (dst == LIMIT) return -24;
        long fd = invoke(279, (word)name, flags, 0, 0);
        if (fd < 0) return fd;
        slots[dst] = fd + 1;
        cloexec[dst] = flags & 1;
        return dst;
    }
    return -22;
}

long shell_call(const word *r, int (*valid)(word, word, int), long (*input)(unsigned char *),
                void (*send)(int, const char *, int)) {
    word nr = r[8], x = r[0], y = r[1], z = r[2];
    unsigned char buf[CAP];
    if (!valid && !input && !send) {
        if (nr == STREAM_OPEN) return open_file((const char *)x, y, z, !!(y & 02000000));
        if (nr == STREAM_FD) return x < LIMIT && slots[x] > 0 ? slots[x] - 1 : -9;
        return -38;
    }
    if (nr == 279) return memory_file(x, y, valid);
    if (nr == 96) return invoke(172, 0, 0, 0, 0);
    if (nr >= 172 && nr <= 178) return invoke(nr, 0, 0, 0, 0);
    if (nr == 35 || nr == 56) return file_at(r, valid);
    if (nr == 17 || nr == 160 || nr == 113) {
        word dst = nr == 113 ? y : x;
        word n = nr == 113 ? 16 : nr == 160 ? 390 : y < CAP ? y : CAP;
        if (!valid(dst, n, 1)) return -14;
        long rc = nr == 113 ? invoke(nr, x, (word)buf, 0, 0) :
                              invoke(nr, (word)buf, nr == 17 ? n : 0, 0, 0);
        if (rc < 0) return rc;
        if (nr == 17) {
            if ((word)rc > n) return -5;
            n = rc;
        }
        for (word i = 0; i < n; ++i) ((unsigned char *)dst)[i] = buf[i];
        return rc;
    }
    if (nr == 73) {
        struct poll_entry { int fd; short events, ready; } entries[LIMIT];
        if (y > LIMIT) return -22;
        if (r[3]) return -38;
        if (z) {
            if (!valid(z, 16, 0)) return -14;
            for (word i = 0; i < 16; ++i)
                if (((const unsigned char *)z)[i]) return -38;
        }
        word bytes = y * sizeof *entries;
        if (bytes && !valid(x, bytes, 1)) return -14;
        for (word i = 0; i < bytes; ++i) ((unsigned char *)entries)[i] = ((unsigned char *)x)[i];
        long ready = 0;
        for (word i = 0; i < y; ++i) {
            struct poll_entry *p = &entries[i];
            p->ready = 0;
            if (p->fd < 0) continue;
            if (p->fd >= LIMIT || !slots[p->fd]) p->ready = 32;
            else if (slots[p->fd] > 0) p->ready = p->events & 5;
            else if (slots[p->fd] != INPUT) p->ready = p->events & 4;
            else if (p->events & 1) {
                if (z || y != 1 || !input) return -38;
                if (input(0) < 0) return -5;
                p->ready = 1;
            }
            if (p->ready) ++ready;
        }
        if (!ready && !z) return -38;
        for (word i = 0; i < bytes; ++i) ((unsigned char *)x)[i] = ((unsigned char *)entries)[i];
        return ready;
    }
    if (x >= LIMIT || !slots[x]) return -9;
    int source = slots[x];
    switch (nr) {
    case 23: return duplicate(source, 0, 0, 0);
    case 24:
        if (x == y || (z & ~02000000ul)) return -22;
        return duplicate(source, y, 1, !!z);
    case 25:
        if (y == 0 || y == 1030) return duplicate(source, z, 0, y == 1030);
        if (y == 1) return cloexec[x];
        if (y == 2) { cloexec[x] = z & 1; return 0; }
        if (y == 3) {
            if (source < 0) return source != INPUT;
            long flags = invoke(25, source - 1, 3, 0, 0);
            if (flags < 0) return flags;
            return (flags & ~0740000l) | ((flags & 0600000l) >> 2) | ((flags & 0140000l) << 2);
        }
        return -22;
    case 29: return -25;
    case 46: return source < 0 ? -22 : invoke(46, source - 1, y, 0, 0);
    case 57: return release(x);
    case 62: return source < 0 ? -29 : invoke(62, source - 1, y, z, 0);
    case 61: case 67: case 80: {
        if (source < 0) return nr == 80 ? -9 : nr == 61 ? -20 : -29;
        word n = nr == 80 ? 128 : z < CAP ? z : CAP;
        if (!valid(y, n, 1)) return -14;
        for (word i = 0; i < n; ++i) buf[i] = 0;
        long count = invoke(nr, source - 1, (word)buf, n, nr == 67 ? r[3] : 0);
        if (count < 0) return count;
        if ((word)count > n) return -5;
        if (nr != 80) n = count;
        for (word i = 0; i < n; ++i) ((unsigned char *)y)[i] = buf[i];
        return count;
    }
    case 63: case 64: {
        if (!z) return 0;
        word n = z < CAP ? z : CAP;
        if (!valid(y, n, nr == 63)) return -14;
        if (nr == 64) {
            if (source == INPUT) return -9;
            for (word i = 0; i < n; ++i) buf[i] = ((const unsigned char *)y)[i];
            if (source > 0) return invoke(64, source - 1, (word)buf, n, 0);
            if (send) send(source == ERROR ? 2 : 1, (const char *)buf, n);
            else console((const char *)buf, n);
            return n;
        }
        if (source == OUTPUT || source == ERROR) return -9;
        long count = source == INPUT ? (input ? input(buf) : -9) :
                                       invoke(63, source - 1, (word)buf, n, 0);
        if (count > (long)n) return -5;
        for (long i = 0; i < count; ++i) ((unsigned char *)y)[i] = buf[i];
        return count;
    }
    default: return -38;
    }
}

long stream_call(const word *r, int (*valid)(word, word, int), long (*input)(unsigned char *)) {
    return shell_call(r, valid, input, 0);
}
