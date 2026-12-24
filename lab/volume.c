#include "host.h"
#include "volume.h"
#include "../macos/port.h"

enum {
    MKNODAT = 33, MKDIRAT = 34, UMOUNT = 39, MOUNT = 40, CHDIR = 49, OPENAT = 56,
    CLOSE = 57, READ = 63, IOCTL = 29, CWD = -100, BLOCK_NODE = 060400,
    VOLUME_DEVICE = 240 << 8, GET_RO = 0x125e, READ_ONLY = 1, NO_SUID = 2,
    NO_DEV = 4, NO_EXEC = 8, NO_ATIME = 1024, READ_ONLY_ERROR = -30
};

static const struct volume_source *backing;
static int io_failed;

word linxnu_volume_bytes(void) {
    return backing ? backing->length : 0;
}

int linxnu_volume_read(word pos, void *dst, word n) {
    if (!backing || io_failed || !dst || !n || n > 4096 || pos > backing->length ||
        n > backing->length - pos || backing->read(backing->context, pos, dst, n)) {
        io_failed = 1;
        return -1;
    }
    return 0;
}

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

static int prepare_device(void) {
    long rc = call(MKNODAT, CWD, (long)"/volume", BLOCK_NODE, VOLUME_DEVICE, 0);
    if (rc) return error("create volume node", rc);
    long fd = open_file("/volume", 0);
    if (fd < 0) return error("open volume", fd);
    int flag = 0;
    rc = call(IOCTL, fd, GET_RO, (long)&flag, 0, 0);
    long closed = close_file(fd);
    if (rc || flag != 1) return error("verify read-only device", rc);
    if (closed) return error("close volume", closed);
    rc = call(MKDIRAT, CWD, (long)"/sample", 0700, 0, 0);
    return rc ? error("mount point", rc) : 0;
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

static int exercise(enum volume_format format, exercise_fn run_shell) {
    if (prepare_device()) return -1;
    static char ext4_options[4096] = "noload";
    static char btrfs_options[4096] = "rescue=nologreplay,subvol=@";
    int ext4 = format == VOLUME_EXT4;
    const char *type = ext4 ? "ext4" : "btrfs";
    long rc = call(MOUNT, (long)"/volume", (long)"/sample", (long)type,
                   READ_ONLY | NO_SUID | NO_DEV | NO_EXEC | NO_ATIME,
                   (long)(ext4 ? ext4_options : btrfs_options));
    if (rc) return error(type, rc);
    static const char release[] = "ID=linxnu-test\n";
    int status = verify_file("/sample/etc/os-release", release, sizeof release - 1) ||
                 verify_file("/sample/usr/lib/linxnu/marker", 0, 65537);
    rc = open_file("/sample/etc/os-release", 1);
    if (rc >= 0) close_file(rc);
    if (rc != READ_ONLY_ERROR) status = error("expected EROFS", rc);
    if (!status) {
        rc = call(CHDIR, (long)"/sample/etc", 0, 0, 0, 0);
        if (rc) status = error("enter volume directory", rc);
        else {
            if (run_shell(identity, shell_call)) status = error("shell failed", -1);
            rc = call(CHDIR, (long)"/", 0, 0, 0, 0);
            if (rc) status = error("leave volume directory", rc);
        }
    }
    rc = call(UMOUNT, (long)"/sample", 0, 0, 0, 0);
    if (rc) return error("unmount volume", rc);
    return status;
}

long linxnu_volume(void *arena, word bytes, void (*output)(const char *, int),
                   unsigned long long (*now)(void), const struct volume_source *source,
                   enum volume_format format, exercise_fn run_shell) {
    if (!source || !source->read || !source->length || source->length % 4096 ||
        (format != VOLUME_EXT4 && format != VOLUME_BTRFS) || !output || !now || !run_shell)
        return -1;
    log_fn = output;
    now_fn = now;
    backing = source;
    linux_start(arena, bytes);
    int status = exercise(format, run_shell);
    linux_stop();
    backing = 0;
    return status || io_failed ? -1 : (long)switch_count();
}
