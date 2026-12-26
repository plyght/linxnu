#include "session.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum {
    CWD = -100, OPENAT2 = 437, DIRECTORY = 0200000, NONBLOCK = 04000, NO_XDEV = 1,
    NO_SYMLINKS = 4, READLINKAT = 78, LINK_LOOP = 40,
    NO_SUID = 2, NO_DEV = 4, NO_EXEC = 8, NO_ATIME = 1024
};

enum verification { VERIFY_LOCAL, VERIFY_REMOTE, VERIFY_PLUGIN };

struct entry {
    uint64_t length, mapped;
    char path[96], member[96];
};

int desktop_binding(size_t, size_t, const char *, size_t);
extern const uint64_t info[2] __asm__("_lx_root_info");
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

static int matches_link(syscall_fn call, const char *path, const char *target) {
    char link[96];
    long args[6] = {CWD, (long)path, (long)link, sizeof link};
    long length = call(READLINKAT, args);
    return length > 0 && length < (long)sizeof link && length == (long)strlen(target) &&
           !memcmp(link, target, (size_t)length);
}

static long open_entry(syscall_fn call, const struct entry *entry) {
    static const char xkb[] = "/usr/share/X11/xkb";
    static const char keymap[] = "/usr/share/xkeyboard-config-2";
    long fd = open_guest(call, entry->path, NONBLOCK);
    if (fd != -LINK_LOOP || !entry->member[0]) return fd;
    if (!memchr(entry->member, 0, sizeof entry->member)) return -LINK_LOOP;
    if (!entry->mapped) {
        if (strncmp(entry->path, xkb, sizeof xkb - 1) || entry->path[sizeof xkb - 1] != '/' ||
            strncmp(entry->member, keymap, sizeof keymap - 1) ||
            strcmp(entry->path + sizeof xkb - 1, entry->member + sizeof keymap - 1) ||
            !matches_link(call, xkb, keymap)) return -LINK_LOOP;
        return open_guest(call, entry->member, NONBLOCK);
    }
    if (strncmp(entry->path, "/usr/lib/", 9)) return -LINK_LOOP;
    const char *base = strrchr(entry->path, '/') + 1;
    size_t prefix = (size_t)(base - entry->path);
    if (strncmp(entry->path, entry->member, prefix)) return -LINK_LOOP;
    const char *target = entry->member + prefix;
    if (strchr(target, '/') || !matches_link(call, entry->path, target)) return -LINK_LOOP;
    return open_guest(call, entry->member, NONBLOCK);
}

static int verify(syscall_fn call, const struct entry *entry, const unsigned char *expected,
                  unsigned char *data, enum verification mode) {
    long fd = open_entry(call, entry);
    if (fd < 0) return -1;
    uint64_t stat[16] = {0};
    long args[6] = {fd, (long)stat};
    int status = call(80, args) || (stat[2] & 0170000) != 0100000 || stat[6] != entry->length;
    if (!status && mode == VERIFY_REMOTE) {
        size_t size = session_hash_bytes(entry->length);
        status = root_client_digests(fd, entry->length, data, size) || memcmp(data, expected, size);
    }
    for (uint64_t used = 0; !status && mode != VERIFY_REMOTE && used < entry->length;) {
        long n = (long)(entry->length - used);
        if (n > SESSION_PART) n = SESSION_PART;
        long read_args[6] = {fd, (long)data, n};
        if (call(63, read_args) != n) {
            status = -1;
            break;
        }
        unsigned char sum[SESSION_HASH];
        digest(data, (size_t)n, sum);
        status = memcmp(sum, expected, sizeof sum);
        if (mode == VERIFY_PLUGIN) data += n;
        expected += sizeof sum;
        used += (uint64_t)n;
    }
    return one(call, 57, fd) || status ? -1 : 0;
}

#ifdef LINXNU_QT_ROOT
int desktop_root_resource(const char *path) {
    size_t n = strlen(path);
    if (n > 1 && path[n - 1] == '/') --n;
    for (size_t i = 0; i < info[1]; ++i) {
        const char *name = entries[i].path;
        if (!strncmp(path, name, n) && (!name[n] || name[n] == '/')) return 1;
    }
    return 0;
}

int desktop_root_plugin(syscall_fn call, size_t index, unsigned char *data, size_t length) {
    if (index >= info[0] || entries[index].length != length) return -1;
    const unsigned char *expected = hashes;
    for (size_t i = 0; i < index; ++i) expected += session_hash_bytes(entries[i].length);
    return verify(call, &entries[index], expected, data, VERIFY_PLUGIN);
}
#endif

static int prepare(syscall_fn call, enum verification mode) {
    uintptr_t bytes = (uintptr_t)hashes - (uintptr_t)entries;
    size_t count = bytes / sizeof *entries;
    if (bytes % sizeof *entries || count != info[1] || !info[0] || info[0] >= count ||
        (uintptr_t)end <= (uintptr_t)hashes) return -1;
    const unsigned char *expected = hashes;
    unsigned char *data = malloc(SESSION_PART);
    if (!data) return -1;
    size_t i = 0;
    for (; i < count; ++i) {
        const struct entry *entry = &entries[i];
        size_t size = session_hash_bytes(entry->length);
        if (!size || *entry->path != '/' ||
            !memchr(entry->path, 0, sizeof entry->path)) break;
        if (i < info[0] && desktop_binding(info[0], i, entry->path, entry->mapped)) break;
        if (size > (uintptr_t)end - (uintptr_t)expected) break;
        if (verify(call, entry, expected, data, mode)) {
            fprintf(stderr, "Unmatched desktop file %s\n", entry->path);
            break;
        }
        expected += size;
    }
    free(data);
    if (i != count || (uintptr_t)expected != (uintptr_t)end) {
        fprintf(stderr, "Linux graphical root verification failed at entry %zu\n", i);
        return -1;
    }
#ifdef LINXNU_QT_ROOT
    const char *name = "Quickshell";
    long dir = open_guest(call, "/etc/xdg/quickshell", DIRECTORY);
#else
    const char *name = "Niri";
    long dir = open_guest(call, "/etc/xdg/niri", DIRECTORY);
#endif
    if (dir < 0) return -1;
    long rc = one(call, 50, dir);
    if (one(call, 57, dir) || rc) return -1;
    long root = open_guest(call, "/", DIRECTORY);
    uint64_t fs[16] = {0};
    long args[6] = {root, (long)fs};
    if (root < 0) return -1;
    rc = call(44, args);
    if (one(call, 57, root) || rc) return -1;
    fprintf(stderr, "Verified %zu %s files on %s Linux root\n", count, name,
            fs[10] & 1 ? "read-only" : "read-write");
    return 0;
}

int desktop_prepare(syscall_fn call) {
    return prepare(call, VERIFY_REMOTE);
}

static int run_desktop(linux_uname_fn identity, service_fn service, syscall_fn call, exercise_fn execute) {
    long fd = open_guest(call, "/tmp", DIRECTORY);
    if (fd < 0 || one(call, 57, fd)) return -1;
    long mount[6] = {(long)"ramfs", (long)"/tmp", (long)"ramfs", NO_SUID | NO_DEV | NO_EXEC | NO_ATIME};
    if (call(40, mount)) return -1;
    long mode[6] = {CWD, (long)"/tmp", 01777};
    long cache[6] = {CWD, (long)"/tmp/fontconfig", 0700};
    int result = -1;
    if (!call(53, mode) && !call(34, cache)) {
#ifdef LINXNU_WINIT_ROOT
        enum { READ_ONLY = 1, REMOUNT = 32, BIND = 4096 };
        fd = open_guest(call, "/run", DIRECTORY);
        mount[1] = (long)"/run";
        if (fd >= 0 && !one(call, 57, fd) && !call(40, mount)) {
            long icons[6] = {CWD, (long)"/run/icons", 0755};
            long seal[6] = {0, mount[1], 0, mount[3] | BIND | REMOUNT | READ_ONLY};
            if (!call(34, icons) && !session_cursors(call) && !call(40, seal))
                result = execute(identity, service, call);
            if (one(call, 39, mount[1])) result = -1;
        }
#else
        result = execute(identity, service, call);
#endif
    }
    if (one(call, 49, (long)"/")) result = -1;
    return one(call, 39, (long)"/tmp") ? -1 : result;
}

int desktop_root(linux_uname_fn identity, service_fn service, syscall_fn call, exercise_fn execute) {
    long saved = open_guest(call, "/", DIRECTORY);
    if (saved < 0) return -1;
    int result = -1;
    if (!one(call, 51, (long)".")) {
        if (!one(call, 49, (long)"/") && !prepare(call, VERIFY_LOCAL))
            result = run_desktop(identity, service, call, execute);
        if (one(call, 50, saved) || one(call, 51, (long)".") || one(call, 49, (long)"/")) result = -1;
    }
    if (one(call, 57, saved)) result = -1;
    return result;
}
