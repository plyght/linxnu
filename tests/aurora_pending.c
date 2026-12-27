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

static int pending, entered;

static int reject(linux_uname_fn identity, service_fn service, syscall_fn call) {
    (void)identity;
    (void)service;
    (void)call;
    ++entered;
    return 1;
}

static unsigned long long now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return 1000000000ull * t.tv_sec + t.tv_nsec;
}

static void inspect(const char *text, int length) {
    static const char expected_message[] = "FAIL Aurora first boot pending\n";
    if (length == sizeof expected_message - 1 && !memcmp(text, expected_message, sizeof expected_message - 1))
        ++pending;
}

int main(int argc, char **argv) {
    (void)argv;
    if (argc != 1 || !getuid() || getuid() != geteuid() || getgid() != getegid() || !verified()) return 64;
    size_t bytes = 192ul << 20;
    void *arena = calloc(1, bytes);
    if (!arena) return 125;
    long result = linxnu_run(arena, bytes, inspect, now, reject);
    free(arena);
    if (result >= 0 || entered || pending != 1) return 125;
    puts("PASS refused the unfinished Aurora installer before the writable session");
    return 0;
}
