#include "../macos/port.h"
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

extern void digest(const unsigned char *, size_t, unsigned char *) __asm__("_linxnu_root_digest");

static const off_t image_size = 4822401024LL;
static const unsigned char expected[32] = {
    0x72, 0x77, 0x1e, 0x27, 0x9d, 0x90, 0x8b, 0xb7, 0x6a, 0xa4, 0x7b, 0x13, 0x29, 0xae, 0x27, 0x14,
    0x71, 0xc9, 0xc9, 0xd9, 0x39, 0x19, 0xf7, 0x05, 0x25, 0xdb, 0x77, 0xb4, 0xb3, 0x9f, 0x2e, 0x79
};

static int temporary(int fd, struct stat *st) {
    int flags = fcntl(fd, F_GETFL);
    return flags >= 0 && (flags & (O_ACCMODE | O_APPEND)) == O_RDWR &&
           !fstat(fd, st) && S_ISREG(st->st_mode) && !st->st_nlink &&
           st->st_uid == geteuid() && (st->st_mode & 07777) == 0600 && st->st_size == image_size;
}

static int verified(void) {
    const char *source = getenv("LINXNU_SAMPLE_FD"), *mode = getenv("LINXNU_DURABILITY");
    if (!source || !*source || *source == '0' || source[strspn(source, "0123456789")] ||
        !mode || strcmp(mode, "write") || getenv("LINXNU_SAMPLE_GPT") || getenv("LINXNU_MEDIA_FD") ||
        getenv("LINXNU_MEDIA_SELECTION") || getenv("LINXNU_MEDIA_ACCESS")) return 0;
    errno = 0;
    long fd = strtol(source, NULL, 10);
    struct stat before, after;
    if (errno || fd < 3 || fd > INT_MAX || !temporary((int)fd, &before) ||
        flock((int)fd, LOCK_EX | LOCK_NB)) return 0;
    void *data = mmap(NULL, image_size, PROT_READ, MAP_PRIVATE, (int)fd, 0);
    if (data == MAP_FAILED) return 0;
    unsigned char sum[32];
    digest(data, image_size, sum);
    if (munmap(data, image_size) || memcmp(sum, expected, sizeof sum) || !temporary((int)fd, &after) ||
        before.st_dev != after.st_dev || before.st_ino != after.st_ino || before.st_mtime != after.st_mtime) return 0;
#ifdef __APPLE__
    return before.st_mtimespec.tv_nsec == after.st_mtimespec.tv_nsec;
#else
    return before.st_mtim.tv_nsec == after.st_mtim.tv_nsec;
#endif
}

enum {
    MKDIRAT = 34, FSTATFS = 44, FCHOWN = 55, CLOSE = 57, WRITE = 64, PREAD = 67, FSTAT = 80,
    SET_TIME = 112, UMASK = 166, OPENAT2 = 437, CWD = -100, DIRECTORY = 0200000, NONBLOCK = 04000,
    APPEND_RW = 02002, CREATE_NEW = 0301, BENEATH = 8, NO_SYMLINKS = 4, USER_ID = 1100, GROUP_ID = 1101
};

static syscall_fn invoke;
static int phase;

static long child(long directory, const char *name, long flags, long mode) {
    long how[] = {flags | NONBLOCK, mode, BENEATH | NO_SYMLINKS};
    return invoke(OPENAT2, (long[6]){directory, (long)name, (long)how, sizeof how});
}

static int finish(long fd) {
    return fd < 0 || invoke(CLOSE, (long[6]){fd}) != 0;
}

static int mount_flags(long fd) {
    unsigned long fs[16] = {0};
    return fd >= 0 && !invoke(FSTATFS, (long[6]){fd, (long)fs}) && fs[0] == 0x9123683e &&
           (fs[10] & 15) == (phase ? 14ul : 15ul);
}

static int occupied(const char *field, unsigned id) {
    if (!*field || (*field == '0' && field[1]) || field[strspn(field, "0123456789")] || strlen(field) > 10) return 1;
    unsigned long value = strtoul(field, NULL, 10);
    return value >= UINT32_MAX || value == id;
}

static int available(char *data, int users) {
    if (!*data) return 0;
    while (*data) {
        char *line = strsep(&data, "\n"), *fields[7];
        if (!data) return 0;
        for (int i = 0; i < (users ? 7 : 4); ++i) {
            fields[i] = strsep(&line, ":");
            if (!fields[i]) return 0;
        }
        if (line || !*fields[0] || !strcmp(fields[0], "linxnu") ||
            occupied(fields[2], users ? USER_ID : GROUP_ID)) return 0;
        if (users) {
            if (occupied(fields[3], GROUP_ID) || !strcmp(fields[5], "/home/linxnu")) return 0;
        } else {
            char *member;
            while ((member = strsep(&fields[3], ","))) if (!strcmp(member, "linxnu")) return 0;
        }
    }
    return 1;
}

static int accounts(long fd, int users) {
    static char data[1 << 20];
    unsigned info[32] = {0};
    if (!mount_flags(fd) || invoke(FSTAT, (long[6]){fd, (long)info}) ||
        (info[4] & 0170022) != 0100000 || info[5] != 1 || info[6]) return 0;
    long n = invoke(PREAD, (long[6]){fd, (long)data, sizeof data, 0});
    if (n <= 0 || n >= (long)sizeof data || data[n - 1] != '\n' || memchr(data, 0, (size_t)n) ||
        invoke(PREAD, (long[6]){fd, (long)(data + n), 1, n})) return 0;
    data[n] = 0;
    return available(data, users);
}

static int append(long fd, const char *data) {
    long n = (long)strlen(data);
    return invoke(WRITE, (long[6]){fd, (long)data, n}) == n;
}

static int assign(long fd, unsigned mode) {
    unsigned info[32] = {0};
    return fd >= 0 && !invoke(FCHOWN, (long[6]){fd, USER_ID, GROUP_ID}) &&
           !invoke(FSTAT, (long[6]){fd, (long)info}) && info[4] == mode &&
           info[6] == USER_ID && info[7] == GROUP_ID;
}

static int populate(long parent, long users, long groups) {
    struct timespec time;
    if (clock_gettime(CLOCK_REALTIME, &time) || invoke(SET_TIME, (long[6]){0, (long)&time}) ||
        invoke(UMASK, (long[6]){077}) < 0 || invoke(MKDIRAT, (long[6]){parent, (long)"linxnu", 0700})) return 0;
    long home = child(parent, "linxnu", DIRECTORY, 0);
    if (home < 0) return 0;
    int ok = assign(home, 040700);
    if (ok) {
        long note = child(home, "installed-note", CREATE_NEW, 0600);
        ok = assign(note, 0100600) && append(note, "existing home document\n");
        if (finish(note)) ok = 0;
    }
    return !finish(home) && ok && append(groups, "linxnu:x:1101:\n") &&
           append(users, "linxnu:!:1100:1101::/home/linxnu:/usr/bin/bash\n");
}

static int setup(linux_uname_fn identity, service_fn service, syscall_fn call) {
    (void)identity;
    (void)service;
    invoke = call;
    if (phase > 1 || finish(child(CWD, "etc/arch-release", 0, 0)) ||
        finish(child(CWD, "usr/bin/bash", 0, 0))) return 1;
    long home = child(CWD, "home", DIRECTORY, 0);
    long users = child(CWD, "etc/passwd", phase ? APPEND_RW : 0, 0);
    long groups = child(CWD, "etc/group", phase ? APPEND_RW : 0, 0);
    int ok = mount_flags(home) && accounts(users, 1) && accounts(groups, 0);
    if (ok) {
        long existing = child(home, "linxnu", DIRECTORY, 0);
        if (existing >= 0) finish(existing);
        ok = existing == -2 && (!phase || populate(home, users, groups));
    }
    if (finish(home)) ok = 0;
    if (finish(users)) ok = 0;
    if (finish(groups)) ok = 0;
    if (ok) ++phase;
    return !ok;
}

static unsigned long long now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return 1000000000ull * t.tv_sec + t.tv_nsec;
}

static void quiet(const char *text, int length) {
    (void)text;
    (void)length;
}

int main(int argc, char **argv) {
    (void)argv;
    if (argc != 1 || !getuid() || getuid() != geteuid() || getgid() != getegid() || !verified()) return 64;
    size_t bytes = 192ul << 20;
    void *arena = calloc(1, bytes);
    if (!arena) return 125;
    long result = linxnu_run(arena, bytes, quiet, now, setup);
    free(arena);
    if (result <= 0 || phase != 2) {
        fprintf(stderr, "Aurora account initialization failed after %d of 2 phases\n", phase);
        return 125;
    }
    puts("PASS verified the disposable Aurora image and initialized the locked Linux account and home");
    return 0;
}
