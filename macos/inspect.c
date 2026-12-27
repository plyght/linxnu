#include "session.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static struct session_account account;

static const char *const large_launchers[] = {
    "org.gnome.Calculator.desktop", "org.gnome.FileRoller.desktop", "org.gnome.Nautilus.desktop",
    "org.gnome.TextEditor.desktop", "org.gnome.baobab.desktop", "org.gnome.clocks.desktop"
};

enum {
    OPENAT = 56, CLOSE = 57, DENTS = 61, PREAD = 67, READLINKAT = 78, FSTAT = 80, STATX = 291, OPENAT2 = 437, CWD = -100,
    DIRECTORY = 0200000, NONBLOCK = 04000, NO_XDEV = 1, NO_MAGICLINKS = 2, NO_SYMLINKS = 4, IN_ROOT = 16,
    EMPTY_PATH = 0x1000, BASIC = 0x7ff, MAX_FILE = 32 << 20, MAX_TOTAL = 512 << 20,
    PATH_ONLY = 010000000, NOFOLLOW = 0400000, DEFAULT_DESKTOP = 16384, MAX_DESKTOP = 32768,
    MAX_ENTRIES = 512, MAX_STEM = 63, POND_FILES = 40, MAX_POND_FILE = 48 << 10, MAX_POND = 192 << 10,
    LARGE_LAUNCHERS = sizeof large_launchers / sizeof *large_launchers,
    MAX_INVENTORY = MAX_ENTRIES * (3 + MAX_STEM + DEFAULT_DESKTOP) + LARGE_LAUNCHERS * (MAX_DESKTOP - DEFAULT_DESKTOP)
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

static int64_t inspect_file(syscall_fn invoke, long fd, uint64_t available, int program) {
    uint8_t info[256] = {0};
    int64_t size = fd;
    if (fd >= 0) {
        long query[6] = {fd, (long)"", EMPTY_PATH, BASIC, (long)info};
        if (invoke(STATX, query)) return -1;
        uint16_t mode;
        memcpy(&mode, info + 28, sizeof mode);
        memcpy(&size, info + 40, sizeof size);
        if ((mode & 0170000) != 0100000 || (mode & 06000) || (program && !(mode & 0111)) || size < 1 ||
            size > MAX_FILE || (uint64_t)size > available) size = -13;
        if (size > 0) {
            uint8_t header[256];
            long count = size < (long)sizeof header ? size : (long)sizeof header;
            long args[6] = {fd, (long)header, count};
            if (invoke(PREAD, args) != count) return -8;
            struct script_command command;
            if (program && session_script_header(header, (size_t)count, &command)) return size;
            if (size < 64 || memcmp(header, "\177ELF\2\1\1", 7) ||
                memcmp(header + 16, "\3\0\267\0", 4)) size = -8;
        }
    }
    return size;
}

static int reply(syscall_fn invoke, long fd, uint64_t *available, int program) {
    int64_t size = inspect_file(invoke, fd, *available, program);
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

static long child(syscall_fn invoke, long dir, const char *name, long flags) {
    long how[3] = {flags, 0, IN_ROOT | NO_XDEV | NO_MAGICLINKS | NO_SYMLINKS};
    long args[6] = {dir, (long)name, (long)how, sizeof how};
    long fd = invoke(OPENAT2, args);
    return fd == -40 || fd == -18 || fd == -20 ? -13 : fd;
}

enum { GRAPHICS_FILES = 184, GRAPHICS_PROFILES = 3, MISSING = 4, UNVERIFIED = 5 };
extern const char *const lx_graphics[GRAPHICS_FILES][1 + GRAPHICS_PROFILES];
extern const char *const lx_pond[POND_FILES];
extern void digest(const unsigned char *, size_t, unsigned char *) __asm__("_linxnu_root_digest");

static long graphics_path(syscall_fn invoke, long root, const char *const *row, uint8_t *status) {
    long fd = child(invoke, root, row[0], PATH_ONLY);
    if (fd != -13) return fd;
    static const char xkb[] = "/usr/share/X11/xkb";
    int keyboard = !strncmp(row[0], xkb, sizeof xkb - 1) && row[0][sizeof xkb - 1] == '/';
    const char *link = keyboard ? xkb : row[0];
    fd = child(invoke, root, link, PATH_ONLY | NOFOLLOW);
    if (fd < 0) return fd;
    char name[96];
    long args[6] = {fd, (long)"", (long)name, sizeof name}, close_args[6] = {fd};
    long length = invoke(READLINKAT, args);
    if (invoke(CLOSE, close_args)) return -1;
    if (length <= 0 || length >= (long)sizeof name) return -13;
    name[length] = 0;
    for (unsigned i = 1; i <= GRAPHICS_PROFILES; ++i) {
        if (!row[i]) continue;
        const char *expected = keyboard ? "/usr/share/xkeyboard-config-2" : strrchr(row[i], '/') + 1;
        if (!strcmp(name, expected)) {
            *status = (uint8_t)i;
            return child(invoke, root, row[i], PATH_ONLY);
        }
    }
    return -13;
}

static int graphics_file(syscall_fn invoke, long root, const char *const *row, uint8_t *data,
                         uint8_t *result, uint64_t *remaining) {
    long fd = graphics_path(invoke, root, row, result);
    if (fd < 0) {
        *result = fd == -2 ? MISSING : UNVERIFIED;
        return fd == -1 ? -1 : 0;
    }
    uint64_t info[16] = {0}, current[16] = {0};
    long query[6] = {fd, (long)info}, close_args[6] = {fd};
    int failed = invoke(FSTAT, query) != 0;
    if (invoke(CLOSE, close_args) || failed) return -1;
    uint64_t size = info[6];
    if ((info[2] & 0176000) != 0100000 || !size || size > MAX_FILE || size > *remaining) {
        *result = UNVERIFIED;
        return 0;
    }
    fd = child(invoke, root, row[*result], NONBLOCK);
    if (fd < 0) return -1;
    query[0] = close_args[0] = fd;
    query[1] = (long)current;
    long read_args[6] = {fd, (long)data, (long)size};
    failed = invoke(FSTAT, query) || info[0] != current[0] || info[1] != current[1] ||
             info[2] != current[2] || size != current[6] || invoke(PREAD, read_args) != (long)size;
    if (invoke(CLOSE, close_args) || failed) return -1;
    *remaining -= size;
    digest(data, size, result + 1);
    return 0;
}

static int graphics(syscall_fn invoke, long root, uint64_t *available) {
    uint8_t result[GRAPHICS_FILES][33] = {{0}};
    uint8_t *data = malloc(MAX_FILE);
    if (!data) return -1;
    size_t i = 0;
    for (; i < GRAPHICS_FILES; ++i) {
        if (graphics_file(invoke, root, lx_graphics[i], data, result[i], available)) break;
    }
    free(data);
    int64_t length = sizeof result;
    if (i != GRAPHICS_FILES || fwrite(&length, 1, sizeof length, stdout) != sizeof length ||
        fwrite(result, 1, sizeof result, stdout) != sizeof result) return -1;
    return fflush(stdout);
}

struct desktop_owner {
    uint32_t uid;
    uint64_t device;
};

static int desktop_stat(syscall_fn invoke, long fd, uint64_t *inode, struct desktop_owner *owner) {
    uint8_t info[256] = {0};
    long query[6] = {fd, (long)"", EMPTY_PATH, BASIC, (long)info};
    if (invoke(STATX, query)) return -1;
    uint32_t mask, links, uid;
    uint16_t mode;
    uint64_t size;
    memcpy(&mask, info, sizeof mask);
    memcpy(&links, info + 16, sizeof links);
    memcpy(&uid, info + 20, sizeof uid);
    memcpy(&mode, info + 28, sizeof mode);
    if ((mask & 0x30f) != 0x30f || uid != (owner ? owner->uid : 0) || (mode & 06022)) return -13;
    if (owner) {
        uint64_t device;
        memcpy(&device, info + 136, sizeof device);
        if (!device || (owner->device && device != owner->device)) return -13;
        owner->device = device;
    }
    if (!inode) return (mode & 0170000) == 0040000 ? 0 : -13;
    memcpy(inode, info + 32, sizeof *inode);
    memcpy(&size, info + 40, sizeof size);
    if ((mode & 0170000) != 0100000 || links != 1 || size > MAX_POND_FILE) return -13;
    return (int)size;
}

static long desktop_directory(syscall_fn invoke, long root, const char *path, size_t length) {
    char parts[96];
    if (!length || length >= sizeof parts) return -13;
    memcpy(parts, path, length);
    parts[length] = 0;
    long parent = root;
    char *name = parts;
    while (name) {
        char *next = strchr(name, '/');
        if (next) *next++ = 0;
        long fd = !*name || *name == '.' ? -13 : child(invoke, parent, name, NONBLOCK | DIRECTORY);
        long close_parent[6] = {parent}, close_fd[6] = {fd};
        int status = parent != root && invoke(CLOSE, close_parent) ? -1 : 0;
        if (fd < 0) return status ? status : fd;
        if (!status) status = desktop_stat(invoke, fd, NULL, NULL);
        if (status) return invoke(CLOSE, close_fd) ? -1 : status;
        parent = fd;
        name = next;
    }
    return parent;
}

static int desktop_read(syscall_fn invoke, long dir, const char *name, int limit, uint8_t *out,
                        uint64_t *available, struct desktop_owner *owner) {
    long fd = child(invoke, dir, name, PATH_ONLY);
    if (fd == -2) return -2;
    if (fd < 0) return fd == -13 ? 0 : -1;
    uint64_t inode, opened;
    int size = desktop_stat(invoke, fd, &inode, owner);
    long close_args[6] = {fd};
    if (invoke(CLOSE, close_args) || size == -1) return -1;
    if (size <= 0 || size > limit) return 0;
    if ((uint64_t)size > *available) return -13;
    fd = child(invoke, dir, name, NONBLOCK);
    if (fd < 0) return fd == -13 ? 0 : -1;
    close_args[0] = fd;
    long args[6] = {fd, (long)out, size};
    if (desktop_stat(invoke, fd, &opened, owner) != size || opened != inode || invoke(PREAD, args) != size) size = -1;
    if (invoke(CLOSE, close_args) || size < 0) return -1;
    *available -= (uint64_t)size;
    return size;
}

static int pond_files(syscall_fn invoke, long shell, uint8_t *data, uint64_t *available) {
    int used = 0;
    for (size_t i = 0; i < POND_FILES; ++i) {
        int limit = MAX_POND - used - 2;
        if (limit <= 0 || *available <= 2) return -13;
        if (limit > MAX_POND_FILE) limit = MAX_POND_FILE;
        const char *path = lx_pond[i], *slash = strrchr(path, '/');
        long dir = slash ? desktop_directory(invoke, shell, path, (size_t)(slash - path)) : shell;
        if (dir < 0) return dir == -2 ? 0 : dir == -13 ? -13 : -1;
        *available -= 2;
        int bytes = desktop_read(invoke, dir, slash ? slash + 1 : path, limit, data + used + 2, available, NULL);
        long close_args[6] = {dir};
        if (dir != shell && invoke(CLOSE, close_args)) return -1;
        if (bytes <= 0) return bytes == -2 ? 0 : bytes == -1 ? -1 : -13;
        data[used++] = (uint8_t)bytes;
        data[used++] = (uint8_t)(bytes >> 8);
        used += bytes;
    }
    return used;
}

static int pond(syscall_fn invoke, long root, uint64_t *available) {
    static uint8_t data[MAX_POND];
    static const char path[] = "usr/share/pond-interface/shell";
    long shell = desktop_stat(invoke, root, NULL, NULL);
    if (!shell) shell = desktop_directory(invoke, root, path, sizeof path - 1);
    if (shell < 0 && shell != -2 && shell != -13) return -1;
    int64_t size = shell < 0 ? (shell == -2 ? 0 : -13) : pond_files(invoke, shell, data, available);
    long close_args[6] = {shell};
    if ((shell >= 0 && invoke(CLOSE, close_args)) || size == -1 ||
        fwrite(&size, 1, sizeof size, stdout) != sizeof size ||
        (size > 0 && fwrite(data, 1, (size_t)size, stdout) != (size_t)size)) return -1;
    return fflush(stdout);
}

static int64_t scan(syscall_fn invoke, long dir, uint8_t *names, uint64_t *desktop_budget,
                    struct desktop_owner *owner) {
    static unsigned char entries[16384];
    int64_t used = 0;
    unsigned count = 0, records = 0;
    for (;;) {
        long args[6] = {dir, (long)entries, sizeof entries};
        long n = invoke(DENTS, args);
        if (n < 0 || (size_t)n > sizeof entries) return -1;
        if (!n) break;
        for (long pos = 0; pos < n;) {
            if (n - pos < 20 || ++count > 16384) return -1;
            if (desktop_budget && count > 4096) return -13;
            uint16_t size;
            memcpy(&size, entries + pos + 16, sizeof size);
            if (size < 20 || size % 8 || size > n - pos) return -1;
            int type = entries[pos + 18];
            const char *name = (const char *)entries + pos + 19;
            size_t len = strnlen(name, size - 19u);
            if (len == size - 19u) return -1;
            pos += size;
            if (!len || !strchr("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789", name[0]) ||
                strspn(name, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.+-_") != len) continue;
            if (desktop_budget) {
                if (len <= 8 || strcmp(name + len - 8, ".desktop")) continue;
                len -= 8;
            } else if (type && type != 8) continue;
            if (len > MAX_STEM) continue;
            if (desktop_budget) {
                if (++records > MAX_ENTRIES) return -13;
                int limit = DEFAULT_DESKTOP;
                for (int i = 0; i < LARGE_LAUNCHERS; ++i)
                    if (!strcmp(name, large_launchers[i])) limit = MAX_DESKTOP;
                if ((size_t)used + 3 + len + (size_t)limit > MAX_INVENTORY) return -13;
                int bytes = desktop_read(invoke, dir, name, limit, names + used + 3 + len, desktop_budget, owner);
                if (bytes < 0) return bytes == -2 ? -1 : bytes;
                names[used++] = (uint8_t)len;
                names[used++] = (uint8_t)bytes;
                names[used++] = (uint8_t)(bytes >> 8);
                memcpy(names + used, name, len);
                used += (int64_t)len + bytes;
                continue;
            }
            long how[3] = {NONBLOCK, 0, IN_ROOT | NO_XDEV | NO_MAGICLINKS | NO_SYMLINKS};
            long open[6] = {dir, (long)name, (long)how, sizeof how};
            long fd = invoke(OPENAT2, open);
            if (fd == -40 || fd == -13) continue;
            if (fd < 0) return -1;
            int64_t length = inspect_file(invoke, fd, MAX_FILE, 1);
            long close_args[6] = {fd};
            if (invoke(CLOSE, close_args) || length == -1) return -1;
            if (length <= 0) continue;
            if (len + 1 > (1 << 20) - (size_t)used) return -1;
            memcpy(names + used, name, len + 1);
            used += (int64_t)len + 1;
        }
    }
    return used;
}

static long personal_directory(syscall_fn invoke, long root, struct desktop_owner *owner) {
    long how[3] = {NONBLOCK | DIRECTORY, 0, IN_ROOT | NO_MAGICLINKS | NO_SYMLINKS};
    long args[6] = {root, (long)"home", (long)how, sizeof how};
    long parent = invoke(OPENAT2, args);
    if (parent < 0) return -13;
    const char *parts[] = {account.name, ".local", "share", "applications"};
    for (size_t i = 0; i < sizeof parts / sizeof *parts; ++i) {
        long fd = child(invoke, parent, parts[i], NONBLOCK | DIRECTORY);
        long close_parent[6] = {parent}, close_fd[6] = {fd};
        int status = invoke(CLOSE, close_parent) ? -1 : 0;
        if (fd < 0) return status ? status : i && fd == -2 ? -2 : -13;
        if (!status) status = desktop_stat(invoke, fd, NULL, owner);
        if (status) return invoke(CLOSE, close_fd) ? -1 : status;
        parent = fd;
    }
    return parent;
}

static int64_t personal_inventory(syscall_fn invoke, long root, uint8_t *names, uint64_t *available) {
    if (session_identity(invoke, 0, 0)) return -1;
    if (session_read_account(invoke, root, &account)) return -13;
    int64_t used = -13;
    if (!session_as_user(invoke, &account)) {
        struct desktop_owner owner = {(uint32_t)account.uid, 0};
        long fd = personal_directory(invoke, root, &owner);
        used = fd < 0 ? (fd == -2 ? 0 : fd) : scan(invoke, fd, names, available, &owner);
        long close_args[6] = {fd};
        if (fd >= 0 && invoke(CLOSE, close_args)) used = -1;
    }
    return session_as_root(invoke) ? -1 : used;
}

static int inventory(syscall_fn invoke, long dir, uint64_t *desktop_budget, int personal) {
    static uint8_t names[MAX_INVENTORY];
    if (dir < 0 && (!desktop_budget || (dir != -2 && dir != -13))) return -1;
    int64_t used;
    if (personal) used = personal_inventory(invoke, dir, names, desktop_budget);
    else used = dir < 0 ? (dir == -2 ? 0 : -13) : scan(invoke, dir, names, desktop_budget, NULL);
    if (used == -1 || fwrite(&used, 1, sizeof used, stdout) != sizeof used ||
        (used > 0 && fwrite(names, 1, (size_t)used, stdout) != (size_t)used)) return -1;
    return fflush(stdout);
}

static int inspect_root(linux_uname_fn identity, service_fn dispatch, syscall_fn invoke) {
    (void)identity;
    (void)dispatch;
    long dir[6] = {CWD, (long)".", DIRECTORY};
    long root = invoke(OPENAT, dir);
    if (root < 0) return -1;
    int result = -1;
    int scanned = 0, listed = 0, personal = 0, checked = 0, shell = 0;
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
        if (!strcmp(path, "/usr/share/pond-interface/shell")) {
            if (shell || pond(invoke, root, &available)) break;
            shell = 1;
            continue;
        }
        if (!strcmp(path, "/usr/share/linxnu-graphics")) {
            if (checked || graphics(invoke, root, &available)) break;
            checked = 1;
            continue;
        }
        if (!strcmp(path, "~/.local/share/applications")) {
            if (!account.name || personal || inventory(invoke, root, &available, 1)) break;
            personal = 1;
            continue;
        }
        if (!strcmp(path, "/usr/share/applications")) {
            if (listed) break;
            listed = 1;
            static const char directory[] = "usr/share/applications";
            long fd = desktop_directory(invoke, root, directory, sizeof directory - 1);
            int failed = inventory(invoke, fd, &available, 0);
            long close_args[6] = {fd};
            if ((fd >= 0 && invoke(CLOSE, close_args)) || failed) break;
            continue;
        }
        int list = !strcmp(path, "/usr/bin");
        if ((list && scanned) || (!list && !valid_path(path))) break;
        if (list) scanned = 1;
        long how[3] = {NONBLOCK | (list ? DIRECTORY : 0), 0, IN_ROOT | NO_XDEV | NO_MAGICLINKS};
        long open_args[6] = {root, (long)path, (long)how, sizeof how};
        long fd = invoke(OPENAT2, open_args);
        int failed = list ? inventory(invoke, fd, NULL, 0) :
                     reply(invoke, fd, &available, !strncmp(path, "/usr/bin/", 9) || !strcmp(path, "/bin/sh"));
        long close_args[6] = {fd};
        if (fd >= 0 && invoke(CLOSE, close_args)) break;
        if (failed) break;
    }
    long close_root[6] = {root};
    return invoke(CLOSE, close_root) ? -1 : result;
}

int main(int argc, char **argv) {
    if (argc != 1 && (argc != 3 || strcmp(argv[1], "--user") || session_account_name(&account, argv[2])))
        return 64;
    size_t size = 96ul << 20;
    void *arena = calloc(1, size);
    if (!arena) return 125;
    long result = linxnu_run(arena, size, quiet, now, inspect_root);
    free(arena);
    return result > 0 ? 0 : 125;
}
