#include "host.h"
#include "volume.h"
#include "../macos/port.h"

enum {
    MKNODAT = 33, MKDIRAT = 34, UMOUNT = 39, MOUNT = 40, CHDIR = 49, OPENAT = 56,
    CLOSE = 57, READ = 63, IOCTL = 29, CWD = -100, BLOCK_NODE = 060400,
    VOLUME_DEVICE = 240 << 8, GET_RO = 0x125e, READ_ONLY = 1, NO_SUID = 2,
    NO_DEV = 4, NO_EXEC = 8, NO_ATIME = 1024, READ_ONLY_ERROR = -30
};

#ifdef LINXNU_ROOT
enum { MAX_READ = 16384 };
static const char shell_directory[] = "/sample";
#else
enum { MAX_READ = 4096 };
static const char shell_directory[] = "/sample/etc";
static unsigned char buffer[32768];
#endif

static const struct volume_source *backing;
static int io_failed;

word linxnu_volume_bytes(void) {
    return backing ? backing->length : 0;
}

int linxnu_volume_read(word pos, void *dst, word n) {
    if (!backing || io_failed || !dst || !n || n > MAX_READ || pos > backing->length ||
        n > backing->length - pos || backing->read(backing->context, pos, dst, n)) {
        io_failed = 1;
        return -1;
    }
    return 0;
}

#ifdef LINXNU_BLOCK_WRITES
static int writing;

int linxnu_volume_writable(void) {
    return writing && !io_failed && backing && backing->write && backing->sync;
}

int linxnu_volume_write(word pos, const void *src, word n) {
    if (!linxnu_volume_writable() || !src || !n || n > MAX_READ || pos > backing->length ||
        n > backing->length - pos || backing->write(backing->context, pos, src, n)) {
        io_failed = 1;
        return -1;
    }
    return 0;
}

int linxnu_volume_sync(void) {
    if (!linxnu_volume_writable() || backing->sync(backing->context)) {
        io_failed = 1;
        return -1;
    }
    return 0;
}
#endif

static void (*log_fn)(const char *, int);
static unsigned long long (*now_fn)(void);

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

#ifndef LINXNU_ROOT
static unsigned char marker_byte(word pos) {
    return (unsigned char)(pos * 37 + pos / 4096 + 11);
}

#ifdef LINXNU_DURABILITY
enum { NO_FOLLOW = 0400000, NONBLOCK = 04000 };
#endif

static int verify_file(const char *path, const char *expected, word size) {
#ifdef LINXNU_DURABILITY
    long fd = open_file(path, NO_FOLLOW | NONBLOCK);
#else
    long fd = open_file(path, 0);
#endif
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
            unsigned char value = expected ? (unsigned char)expected[pos] : marker_byte(pos);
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

#endif

static long identity(char *dst) {
    return call(160, (long)dst, 0, 0, 0, 0);
}

static int visit_shell(exercise_fn run_shell) {
    long rc = call(CHDIR, (long)shell_directory, 0, 0, 0, 0);
    if (rc) return error("enter volume directory", rc);
    int status = run_shell(identity, shell_call, linux_syscall) ? error("shell failed", -1) : 0;
    rc = call(CHDIR, (long)"/", 0, 0, 0, 0);
    return rc ? error("leave volume directory", rc) : status;
}

#ifndef LINXNU_ROOT
static int mount_volume(enum volume_format format, int readonly) {
    static char ext4_options[4096] = "noload";
    static char btrfs_options[4096] = "rescue=nologreplay,subvol=@";
    int ext4 = format == VOLUME_EXT4;
    const char *type = ext4 ? "ext4" : "btrfs";
    char *options = ext4 ? ext4_options : btrfs_options;
#ifdef LINXNU_DURABILITY
    static char ext4_write[4096] = "errors=remount-ro,nodiscard";
    static char btrfs_write[4096] = "subvol=@,nodiscard";
    if (!readonly) options = ext4 ? ext4_write : btrfs_write;
#else
    if (readonly != READ_ONLY) return -1;
#endif
    long rc = call(MOUNT, (long)"/volume", (long)"/sample", (long)type,
                   readonly | NO_SUID | NO_DEV | NO_EXEC | NO_ATIME, (long)options);
    return rc ? error(type, rc) : 0;
}

#endif

static int unmount_volume(void) {
#ifdef LINXNU_ROOT
    if (unmount_linux_home()) return error("unmount Linux home", -1);
#endif
    long rc = call(UMOUNT, (long)"/sample", 0, 0, 0, 0);
    return rc ? error("unmount volume", rc) : 0;
}

#ifdef LINXNU_BLOCK_WRITES
enum { SET_RO = 0x125d, FSYNC = 82, SYNCFS = 267 };
static int allow_writes(void) {
    long fd = open_file("/volume", 0);
    if (fd < 0) return error("open volume", fd);
    int flag = 0;
    long rc = call(IOCTL, fd, SET_RO, (long)&flag, 0, 0);
    flag = 1;
    if (!rc) rc = call(IOCTL, fd, GET_RO, (long)&flag, 0, 0);
    long closed = close_file(fd);
    if (rc || flag) return error("unlock volume", rc);
    return closed ? error("close volume", closed) : 0;
}
#endif

#ifdef LINXNU_DURABILITY
enum { WRITE = 64, CREATE_NEW = 1 | 64 | 128 };
static const char output_path[] = "/sample/etc/round-trip";
static const char data_path[] = "/sample/etc/round-trip-data";

static int absent(const char *path) {
    long fd = open_file(path, NO_FOLLOW | NONBLOCK);
    if (fd >= 0) close_file(fd);
    return fd == -2 ? 0 : error("expected fresh fixture", fd);
}

static int check_written(void) {
    static const char expected[] = "created in Linux\nappended in Linux\n";
    return verify_file(output_path, expected, sizeof expected - 1) ||
           verify_file(data_path, 0, 65537);
}

static int sync_close(long fd, int directory) {
    if (fd < 0) return error("open to sync", fd);
    long rc = call(FSYNC, fd, 0, 0, 0, 0);
    if (!rc && directory) rc = call(SYNCFS, fd, 0, 0, 0, 0);
    long closed = close_file(fd);
    if (rc) return error("sync test volume", rc);
    return closed ? error("close synced file", closed) : 0;
}

static int write_data(void) {
    long fd = call(OPENAT, CWD, (long)data_path, CREATE_NEW, 0600, 0);
    if (fd < 0) return error("create data", fd);
    for (word pos = 0; pos < 65537;) {
        word n = 65537 - pos;
        if (n > sizeof buffer) n = sizeof buffer;
        for (word i = 0; i < n; ++i) buffer[i] = marker_byte(pos + i);
        long rc = call(WRITE, fd, (long)buffer, n, 0, 0);
        if (rc != (long)n) {
            close_file(fd);
            return error("write test data", rc);
        }
        pos += n;
    }
    return sync_close(fd, 0);
}

static int write_volume(enum volume_format format, exercise_fn run_shell) {
    writing = 1;
    int status = allow_writes() || mount_volume(format, 0);
    if (!status) {
        status = visit_shell(run_shell) || sync_close(open_file(output_path, NO_FOLLOW | NONBLOCK), 0) ||
                 write_data() || sync_close(open_file("/sample/etc", 0), 1) || check_written();
        if (unmount_volume()) status = -1;
    }
    if (linxnu_volume_sync()) status = -1;
    writing = 0;
    return status;
}
#endif

static int exercise(enum volume_format format, exercise_fn run_shell) {
#ifdef LINXNU_ROOT
    if (prepare_device() || mount_linux_root(format)) return error("mount Linux root", -1);
    int status = io_failed;
#ifdef LINXNU_PERSISTENCE
    if (!status && backing->preflight) status = visit_shell(run_shell);
    if (unmount_volume() || status || io_failed) return -1;
    writing = 1;
    status = allow_writes() || mount_writable_root();
    if (!status) {
        long fd = open_file("/sample", 0);
        if (fd < 0) status = -1;
        else {
            status = visit_shell(run_shell);
            if (call(SYNCFS, fd, 0, 0, 0, 0)) status = -1;
            if (close_file(fd)) status = -1;
        }
        if (unmount_volume()) status = -1;
    }
    if (linxnu_volume_sync()) status = -1;
    writing = 0;
    return status;
#endif
#else
    if (prepare_device() || mount_volume(format, READ_ONLY)) return -1;
    static const char release[] = "ID=linxnu-test\n";
    int status = verify_file("/sample/etc/os-release", release, sizeof release - 1) ||
                 verify_file("/sample/usr/lib/linxnu/marker", 0, 65537);
    long rc = open_file("/sample/etc/os-release", 1);
    if (rc >= 0) close_file(rc);
    if (rc != READ_ONLY_ERROR) status = error("expected EROFS", rc);
#ifdef LINXNU_DURABILITY
    if (!status && backing->write) {
        status = absent(output_path) || absent(data_path);
        if (unmount_volume() || status || io_failed) return -1;
        return write_volume(format, run_shell);
    }
    if (!status) status = check_written();
#endif
#endif
    if (!status) status = visit_shell(run_shell);
    return unmount_volume() ? -1 : status;
}

long linxnu_volume(void *arena, word bytes, void (*output)(const char *, int),
                   unsigned long long (*now)(void), const struct volume_source *source,
                   enum volume_format format, exercise_fn run_shell) {
    if (!source || !source->read || !source->length || source->length % 4096 ||
        (format != VOLUME_EXT4 && format != VOLUME_BTRFS) || !output || !now || !run_shell)
        return -1;
#ifdef LINXNU_BLOCK_WRITES
    if (!!source->write != !!source->sync) return -1;
#endif
#ifdef LINXNU_PERSISTENCE
    if (!source->write || (source->preflight != 0 && source->preflight != 1)) return -1;
#endif
    log_fn = output;
    now_fn = now;
    backing = source;
    linux_start_hosted(arena, bytes);
    int status = exercise(format, run_shell);
    linux_stop();
    backing = 0;
    return status || io_failed ? -1 : (long)switch_count();
}
