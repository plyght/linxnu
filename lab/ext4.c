#include "host.h"
#include "../macos/port.h"

enum {
    MKNODAT = 33, MKDIRAT = 34, UMOUNT = 39, MOUNT = 40, CHDIR = 49, OPENAT = 56,
    CLOSE = 57, READ = 63, WRITE = 64, IOCTL = 29, FSYNC = 82,
    CWD = -100, BLOCK_NODE = 060600, RAM0 = 1 << 8,
    SET_RO = 0x125d, GET_RO = 0x125e, READ_ONLY = 1, NO_SUID = 2,
    NO_DEV = 4, NO_EXEC = 8, NO_ATIME = 1024, READ_ONLY_ERROR = -30,
    IMAGE_BYTES = 16 << 20
};

static void (*log_fn)(const char *, int);
static unsigned long long (*now_fn)(void);
static unsigned char buffer[32768];

void console(const char *s, int n) { log_fn(s, n); }
unsigned long long clock_ns(void) { return now_fn(); }
void fail(const char *s) { puts_host(s); __builtin_trap(); }

static long call(long nr, long a, long b, long c, long d, long e) {
    long args[] = {a, b, c, d, e, 0};
    return lkl_syscall(nr, args);
}

static int error(const char *action, long rc) {
    puts_host("FAIL ");
    puts_host(action);
    puts_host(" 0x");
    hex((word)rc);
    puts_host("\n");
    return -1;
}

static long open_file(const char *name, int mode) {
    return call(OPENAT, CWD, (long)name, mode, 0, 0);
}

static long close_file(long fd) {
    return call(CLOSE, fd, 0, 0, 0, 0);
}

static int transfer(const unsigned char *image, int loading) {
    long fd = open_file("/ram", loading ? 2 : 0);
    if (fd < 0) return error("open RAM disk", fd);
    int status = 0;
    for (word pos = 0; pos < IMAGE_BYTES; pos += sizeof buffer) {
        long rc = call(loading ? WRITE : READ, fd, (long)(loading ? image + pos : buffer),
                       sizeof buffer, 0, 0);
        if (rc != sizeof buffer) {
            status = error("RAM disk transfer", rc);
            break;
        }
        if (!loading) {
            for (word i = 0; i < sizeof buffer; ++i) {
                if (buffer[i] != image[pos+i]) {
                    status = error("changed image byte", pos+i);
                    break;
                }
            }
            if (status) break;
        }
    }
    int flag = 1;
    if (!status && loading) {
        long rc = call(FSYNC, fd, 0, 0, 0, 0);
        if (!rc) rc = call(IOCTL, fd, SET_RO, (long)&flag, 0, 0);
        if (rc) status = error("seal RAM disk", rc);
    }
    flag = 0;
    if (!status && (call(IOCTL, fd, GET_RO, (long)&flag, 0, 0) || flag != 1))
        status = error("RAM disk protection", flag);
    long rc = close_file(fd);
    return rc ? error("close RAM disk", rc) : status;
}

static int verify_file(const char *path, const char *expected, word size) {
    long fd = open_file(path, 0);
    if (fd < 0) return error(path, fd);
    int status = 0;
    word pos = 0;
    while (pos < size) {
        long n = call(READ, fd, (long)buffer, sizeof buffer, 0, 0);
        if (n <= 0 || (word)n > size - pos) {
            status = error("unexpected file length", n);
            break;
        }
        for (long i = 0; i < n; ++i, ++pos) {
            unsigned char value = expected ? (unsigned char)expected[pos] :
                                  (unsigned char)(pos * 37 + pos / 4096 + 11);
            if (buffer[i] != value) {
                status = error("unexpected content", pos);
                break;
            }
        }
        if (status) break;
    }
    if (!status && call(READ, fd, (long)buffer, 1, 0, 0))
        status = error("expected EOF", pos);
    long rc = close_file(fd);
    return rc ? error("close file", rc) : status;
}

static long identity(char *dst) {
    return call(160, (long)dst, 0, 0, 0, 0);
}

static int exercise(const unsigned char *image, exercise_fn run_shell) {
    long rc = call(MKNODAT, CWD, (long)"/ram", BLOCK_NODE, RAM0, 0);
    if (rc) return error("create RAM disk node", rc);
    if (transfer(image, 1)) return -1;
    rc = call(MKDIRAT, CWD, (long)"/sample", 0700, 0, 0);
    if (rc) return error("mount point", rc);
    static char options[4096] = "noload";
    rc = call(MOUNT, (long)"/ram", (long)"/sample", (long)"ext4",
              READ_ONLY | NO_SUID | NO_DEV | NO_EXEC | NO_ATIME, (long)options);
    if (rc) return error("mount ext4", rc);
    static const char release[] = "ID=linxnu-test\n";
    int status = verify_file("/sample/etc/os-release", release, sizeof release - 1) ||
                 verify_file("/sample/usr/lib/linxnu/marker", 0, 65537);
    rc = open_file("/sample/etc/os-release", 1);
    if (rc >= 0) close_file(rc);
    if (rc != READ_ONLY_ERROR) status = error("expected EROFS", rc);
    if (!status) {
        rc = call(CHDIR, (long)"/sample/etc", 0, 0, 0, 0);
        if (rc) status = error("enter ext4 directory", rc);
        else {
            if (run_shell(identity, shell_call)) status = error("shell failed", -1);
            rc = call(CHDIR, (long)"/", 0, 0, 0, 0);
            if (rc) status = error("leave ext4 directory", rc);
        }
    }
    rc = call(UMOUNT, (long)"/sample", 0, 0, 0, 0);
    if (rc) return error("unmount ext4", rc);
    if (transfer(image, 0) || status) return -1;
    puts_host("PASS ext4 nested reads, 65537 marker bytes, EROFS, unmount and 16 MiB unchanged\n");
    return 0;
}

long linxnu_ext4(void *arena, word bytes, void (*output)(const char *, int),
                 unsigned long long (*now)(void), const unsigned char *image, word length,
                 exercise_fn run_shell) {
    if (!image || length != IMAGE_BYTES || !output || !now || !run_shell) return -1;
    log_fn = output;
    now_fn = now;
    linux_start(arena, bytes);
    int status = exercise(image, run_shell);
    linux_stop();
    return status ? -1 : (long)switch_count();
}
