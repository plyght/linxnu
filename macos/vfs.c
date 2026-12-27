#include "session.h"
#include "../threads/runtime.h"
#include "../wayland/server.h"
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

enum { CWD = -100, DIRECTORY = 0200000, CLOEXEC_LINUX = 02000000 };
struct proc_snapshot {
    unsigned refs;
    slot offset, size;
    char bytes[];
};

struct watch {
    struct watch *next;
    int fd, ends[2], ready, flags, refs;
};
static struct watch *watches;

struct peer {
    int channel, cwd, mask, handles[SESSION_MAX];
    struct proc_snapshot *snapshots[SESSION_MAX];
    int graphical;
    unsigned char digestible[SESSION_MAX];
    struct watch *watch[SESSION_MAX];
#ifdef LINXNU_SESSION_USER
    struct wal_handle *wal[SESSION_MAX];
#endif
    int received, outgoing;
    size_t used, pending;
    struct packet *packet;
};
static struct peer peers[SESSION_PEERS];
static syscall_fn kernel;
#ifdef LINXNU_SESSION_USER
static struct {
    const char *name;
    char home[SESSION_HOME];
    char nodename[65];
    long uid, gid;
} account;

#ifdef LINXNU_SESSION_RW
static struct {
    long uid, gid;
    slot type, root_id, home_id, inode;
    int owner, dirty, reported;
    long volume, deadline;
} checked;
static int stop_input;
static atomic_int stop_output, stopping;
_Static_assert(ATOMIC_INT_LOCK_FREE == 2, "mount signal notification");

static void request_stop(int number) {
    int saved = errno;
    if (!atomic_exchange(&stopping, 1)) {
        unsigned char byte = (unsigned char)number;
        int fd = atomic_load(&stop_output);
        while (write(fd, &byte, 1) < 0 && errno == EINTR) {}
    }
    errno = saved;
}

int session_mount_signals(void) {
    int ends[2];
    if (pipe(ends) || fcntl(ends[0], F_SETFD, FD_CLOEXEC) || fcntl(ends[1], F_SETFD, FD_CLOEXEC) ||
        fcntl(ends[1], F_SETFL, O_NONBLOCK)) return -1;
    stop_input = ends[0];
    atomic_store(&stop_output, ends[1]);
    struct sigaction action = {0};
    action.sa_handler = request_stop;
    action.sa_flags = SA_RESTART;
    if (sigemptyset(&action.sa_mask) || sigaddset(&action.sa_mask, SIGINT) ||
        sigaddset(&action.sa_mask, SIGTERM) || sigaddset(&action.sa_mask, SIGHUP) ||
        sigaction(SIGINT, &action, NULL) || sigaction(SIGTERM, &action, NULL) ||
        sigaction(SIGHUP, &action, NULL)) return -1;
    return sigprocmask(SIG_UNBLOCK, &action.sa_mask, NULL);
}
#endif

int session_user(const char *name) {
    if (!session_name(name) || !strcmp(name, "root")) return -1;
    account.name = name;
    int n = snprintf(account.home, sizeof account.home, "/home/%s", name);
    return n < 0 || n >= (int)sizeof account.home;
}
#endif
extern const unsigned char elf[] __asm__("_session_elf");
extern const unsigned char end[] __asm__("_session_elf_end");

static int receive_part(struct peer *s, size_t length) {
    ssize_t n = session_receive(s->channel, (unsigned char *)s->packet + s->used, length - s->used,
                                s->used ? NULL : &s->received, MSG_DONTWAIT);
    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return 0;
    if (n <= 0) return -1;
    s->used += (size_t)n;
    return s->used == length;
}

static long call(long nr, long a, long b, long c, long d, long e) {
    long args[6] = {a,b,c,d,e,0};
    return kernel(nr, args);
}

static long single(long nr, long a) { return call(nr, a, 0, 0, 0, 0); }
static long close_linux(long fd) { return single(57, fd); }
static int queue_descriptor(struct peer *s, int fd) {
    int copy = fcntl(fd, F_DUPFD_CLOEXEC, 3);
    if (copy < 0) return -24;
    s->outgoing = copy + 1;
    return 0;
}

static long open_linux(long dir, const char *p, long flags, long mode) {
    return call(56, dir, (long)p, flags, mode, 0);
}

#ifndef LINXNU_ROOT
static int prepare(void) {
    const char *dirs[] = {"/bin", "/tmp", "/home", "/etc", "/usr", "/dev"};
    for (size_t i = 0; i < sizeof dirs / sizeof *dirs; ++i) {
        long rc = call(34, CWD, (long)dirs[i], 0755, 0, 0);
        if (rc && rc != -17) return -1;
    }
    long fd = open_linux(CWD, "/bin/busybox", 0xc1, 0755);
    if (fd < 0) return -1;
    long bytes = (long)end - (long)elf;
    long wrote = call(64, fd, (long)elf, bytes, 0, 0);
    if (close_linux(fd) || wrote != bytes) return -1;
    const char *apps[] = {
        "sh", "ash", "basename", "cat", "chmod", "cksum", "cmp", "cp", "cut", "date",
        "dirname", "echo", "env", "expr", "false", "find", "grep", "head", "id", "ln",
        "ls", "mkdir", "mktemp", "mv", "od", "paste", "printf", "pwd", "readlink",
        "realpath", "rm", "rmdir", "sed", "seq", "sha256sum", "sleep", "sort", "stat",
        "tail", "tee", "test", "touch", "tr", "true", "uname", "uniq", "wc", "xargs"
    };
    for (size_t i = 0; i < sizeof apps / sizeof *apps; ++i) {
        char dst[64];
        int n = snprintf(dst, sizeof dst, "/bin/%s", apps[i]);
        if (n <= 0 || n >= (int)sizeof dst || call(36, (long)"busybox", CWD, (long)dst, 0, 0))
            return -1;
    }
    if (call(36, (long)"/bin", CWD, (long)"/usr/bin", 0, 0)) return -1;
    long null = call(33, CWD, (long)"/dev/null", 020666, 0x103, 0);
    if (null && null != -17) return -1;
    return 0;
}

#endif

#ifdef LINXNU_SESSION_USER
struct wal_region {
    int reader, writer;
};
struct wal_index {
    struct wal_index *next;
    slot device, inode;
    unsigned users;
    int initialized;
    struct wal_region regions[SESSION_WAL_REGIONS];
};
struct wal_handle {
    struct wal_index *index;
    unsigned refs;
    int writable, lock;
};
static struct wal_index *indexes;
static unsigned region_count;
enum { WAL_DMS = 128, WAL_SHARED = 1, WAL_EXCLUSIVE = 2, WAL_LIMIT = 64 };

static int wal_stat(int fd, slot *info) {
    return !call(80, fd, (long)info, 0, 0, 0) && account.uid &&
           (info[2] & 0170022) == 0100000 && info[2] >> 32 == 1 && (unsigned)info[3] == account.uid;
}

static struct wal_handle *wal_open(int fd, const char *path, slot flags) {
    size_t n = strlen(path);
    slot info[16];
    if (n <= 4 || strcmp(path + n - 4, "-shm") || (flags & (010000000 | 1)) || !wal_stat(fd, info)) return NULL;
    struct wal_handle *handle = calloc(1, sizeof *handle);
    if (!handle) return NULL;
    struct wal_index *index = indexes;
    while (index && (index->device != info[0] || index->inode != info[1])) index = index->next;
    if (!index) {
        index = calloc(1, sizeof *index);
        if (!index) { free(handle); return NULL; }
        index->device = info[0];
        index->inode = info[1];
        index->next = indexes;
        indexes = index;
    }
    ++index->users;
    *handle = (struct wal_handle){index, 1, !!(flags & 2), 0};
    return handle;
}

static struct wal_handle *wal_share(struct wal_handle *handle) {
    if (handle) ++handle->refs;
    return handle;
}

static void wal_reset(struct wal_index *index) {
    for (unsigned i = 0; i < SESSION_WAL_REGIONS; ++i) {
        struct wal_region *region = &index->regions[i];
        if (!region->writer) continue;
        close(region->writer - 1);
        close(region->reader - 1);
        *region = (struct wal_region){0};
        --region_count;
    }
    index->initialized = 0;
}

static void wal_close(struct wal_handle *handle) {
    if (!handle || --handle->refs) return;
    struct wal_index *index = handle->index;
    free(handle);
    if (--index->users) return;
    struct wal_index **link = &indexes;
    while (*link != index) link = &(*link)->next;
    *link = index->next;
    wal_reset(index);
    free(index);
}

static void wal_lock(struct wal_handle *handle, const unsigned char *record) {
    if (!handle) return;
    int16_t type, whence;
    int64_t start, length;
    memcpy(&type, record, 2);
    memcpy(&whence, record + 2, 2);
    memcpy(&start, record + 8, 8);
    memcpy(&length, record + 16, 8);
    if (!whence && start >= 0 && length >= 0 &&
        (start > WAL_DMS || (length && length <= WAL_DMS - start))) return;
    handle->lock = 0;
    if (whence || start != WAL_DMS || length != 1) return;
    if (type == 0) handle->lock = WAL_SHARED;
    if (type == 1) handle->lock = WAL_EXCLUSIVE;
}

static int wal_backing(struct wal_region *region) {
    char path[] = "/tmp/.linxnu-wal.XXXXXX";
    int writer = mkstemp(path);
    if (writer < 0) return 0;
    int reader = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
    struct stat a, b;
    if (unlink(path) || reader < 0 || fcntl(writer, F_SETFD, FD_CLOEXEC) ||
        fstat(writer, &a) || fstat(reader, &b) || a.st_dev != b.st_dev || a.st_ino != b.st_ino ||
        !S_ISREG(a.st_mode) || a.st_nlink || a.st_uid != geteuid() || (a.st_mode & 077) ||
        ftruncate(writer, SESSION_WAL_BYTES)) {
        close(writer);
        if (reader >= 0) close(reader);
        return 0;
    }
    *region = (struct wal_region){reader + 1, writer + 1};
    return 1;
}

static long wal_region(struct peer *s, slot token, int fd, slot offset, slot access) {
    if (fd < 0) return -9;
    if ((access != 1 && access != 3) || offset % SESSION_WAL_BYTES ||
        offset / SESSION_WAL_BYTES >= SESSION_WAL_REGIONS) return -22;
    struct wal_handle *handle = s->wal[token];
    slot info[16];
    if (!handle || handle->lock != WAL_SHARED || ((access & 2) && !handle->writable) ||
        !wal_stat(fd, info) || info[6] < offset + SESSION_WAL_BYTES) return -13;
    struct wal_index *index = handle->index;
    if (!index->initialized || info[0] != index->device || info[1] != index->inode) return -13;
    struct wal_region *region = &index->regions[offset / SESSION_WAL_BYTES];
    if (!region->writer) {
        if (region_count >= WAL_LIMIT || !wal_backing(region)) return -12;
        ++region_count;
    }
    return queue_descriptor(s, (access == 1 ? region->reader : region->writer) - 1);
}
#endif

static long close_handle(struct peer *s, int i) {
#ifdef LINXNU_SESSION_USER
    wal_close(s->wal[i]);
    s->wal[i] = NULL;
#endif
    struct proc_snapshot *data = s->snapshots[i];
    if (data && !--data->refs) free(data);
    s->snapshots[i] = NULL;
    struct watch *w = s->watch[i];
    s->watch[i] = NULL;
    if (w && !--w->refs) {
        struct watch **link = &watches;
        while (*link != w) link = &(*link)->next;
        *link = w->next;
        close(w->ends[0]);
        close(w->ends[1]);
        close_linux(w->fd);
        free(w);
    }
    int fd = s->handles[i] - 1;
    s->handles[i] = 0;
    return close_linux(fd);
}

static struct proc_snapshot *share_snapshot(struct proc_snapshot *data) {
    if (data) ++data->refs;
    return data;
}

static struct watch *share_watch(struct watch *w) {
    if (w) ++w->refs;
    return w;
}

static int signal_watches(int reading) {
    for (struct watch *w = watches; w; w = w->next) {
        if (w->ready && !reading) continue;
        struct pollfd file = {w->fd, 1, 0};
        long timeout[2] = {0};
        long rc = call(73, (long)&file, 1, (long)timeout, 0, 0);
        if (rc < 0 || (file.revents & ~1)) return -1;
        if (w->ready == !!rc) continue;
        char byte = 1;
        ssize_t n;
        do n = rc ? send(w->ends[1], &byte, 1, MSG_DONTWAIT) :
                    recv(w->ends[0], &byte, 1, MSG_DONTWAIT); while (n < 0 && errno == EINTR);
        if (n != 1) return -1;
        w->ready = !!rc;
    }
    return 0;
}

static int discard(struct peer *s) {
    int result = 0;
    if (s->channel >= 0) close(s->channel);
    if (s->received) close(s->received - 1);
    if (s->outgoing) close(s->outgoing - 1);
    free(s->packet);
    if (s->cwd >= 0 && close_linux(s->cwd)) result = -1;
    for (int i = 0; i < SESSION_MAX; ++i)
        if (s->handles[i] && close_handle(s, i)) result = -1;
    *s = (struct peer){.channel = -1, .cwd = -1};
    return result;
}

static long replicate(struct peer *src, int fd) {
    if (fd < 0) return -22;
    int i;
    for (i = 0; i < SESSION_PEERS && peers[i].channel >= 0; ++i) {}
    if (i == SESSION_PEERS) return -11;
    struct peer *dst = &peers[i];
    dst->cwd = (int)single(23, src->cwd);
    if (dst->cwd < 0) return dst->cwd;
    for (int j = 0; j < SESSION_MAX; ++j) {
        if (!src->handles[j]) continue;
        long clone = single(23, src->handles[j] - 1);
        if (clone < 0) {
            discard(dst);
            return clone;
        }
        dst->handles[j] = (int)clone + 1;
        dst->snapshots[j] = share_snapshot(src->snapshots[j]);
        dst->watch[j] = share_watch(src->watch[j]);
#ifdef LINXNU_SESSION_USER
        dst->wal[j] = wal_share(src->wal[j]);
#endif
    }
    dst->mask = src->mask;
    dst->channel = fd;
    return 0;
}

static long remember(struct peer *s, long fd) {
    if (fd < 0) return fd;
    for (int i = 0; i < SESSION_MAX; ++i) {
        if (s->handles[i]) continue;
        s->handles[i] = (int)fd + 1;
        s->digestible[i] = 0;
        return i;
    }
    close_linux(fd);
    return -24;
}

static int lookup(struct peer *s, slot token) {
    return token < SESSION_MAX ? s->handles[token] - 1 : -1;
}

static long create_watch(struct peer *s, slot flags) {
    if (flags & ~04000ul) return -22;
    long token = remember(s, single(26, 04000));
    if (token < 0) return token;
    struct watch *w = calloc(1, sizeof *w);
    if (!w || socketpair(AF_UNIX, SOCK_STREAM, 0, w->ends)) {
        int error = w ? -24 : -12;
        close_handle(s, (int)token);
        free(w);
        return error;
    }
    w->fd = (int)single(23, lookup(s, token));
    if (w->fd < 0) {
        int error = w->fd;
        close_handle(s, (int)token);
        close(w->ends[0]);
        close(w->ends[1]);
        free(w);
        return error;
    }
    w->flags = (int)flags;
    w->next = watches;
    watches = w;
    s->watch[token] = share_watch(w);
    if (queue_descriptor(s, w->ends[0])) {
        close_handle(s, (int)token);
        return -24;
    }
    return token;
}

#if defined(LINXNU_ROOT) && defined(LINXNU_THREADS)
static struct {
    const char *path;
    slot dev, ino;
} resources[THREAD_RESOURCES] = {
    [THREAD_MEMINFO] = {.path = "/proc/meminfo"},
    [THREAD_UPTIME] = {.path = "/proc/uptime"}
};

static long snapshot_open(struct peer *s, int i) {
    slot stat[16] = {0};
    long rc = call(80, s->handles[i] - 1, (long)stat, 0, 0, 0);
    if (rc) return rc;
    for (int file = 0; file < THREAD_RESOURCES; ++file) {
        if (stat[0] != resources[file].dev || stat[1] != resources[file].ino) continue;
        char buf[4096];
        int n = thread_resource_read(file, buf, sizeof buf);
        if (n <= 0 || n >= (int)sizeof buf) return -5;
        struct proc_snapshot *data = malloc(sizeof *data + n);
        if (!data) return -12;
        *data = (struct proc_snapshot){.refs = 1, .size = (slot)n};
        memcpy(data->bytes, buf, n);
        s->snapshots[i] = data;
        break;
    }
    return 0;
}
#endif

static long snapshot_read(struct proc_snapshot *data, struct packet *p, slot *out) {
    slot count = p->arg[1], pos = p->nr == 67 ? p->arg[2] : data->offset;
    if ((long)pos < 0 || count > SESSION_IO) return -22;
    if (pos >= data->size) return 0;
    if (count > data->size - pos) count = data->size - pos;
    memcpy(p->bytes, data->bytes + pos, count);
    if (p->nr == 63) data->offset += count;
    *out = count;
    return (long)count;
}

static long replace_directory(struct peer *s, long fd) {
    if (fd < 0) return fd;
    long rc = single(50, fd);
    if (rc) close_linux(fd);
    else {
        close_linux(s->cwd);
        s->cwd = (int)fd;
    }
    return rc;
}

#ifdef BUNDLE
extern void digest(const unsigned char *, size_t, unsigned char *) __asm__("_linxnu_root_digest");
enum { PART = SESSION_PART, DIGEST_BYTES = SESSION_HASH };

static long check_size(int fd, slot length) {
    slot stat[16] = {0};
    long rc = call(80, fd, (long)stat, 0, 0, 0);
    if (rc) return rc;
    if ((stat[2] & 0170000) != 0100000) return -13;
    return stat[6] == length ? 0 : -8;
}

static long file_digests(int fd, struct packet *p, slot *out) {
    slot length = p->arg[1], bytes = session_hash_bytes(length);
    if (!bytes || bytes > SESSION_IO || p->size || p->arg[2] || p->arg[3] || p->arg[4]) return -22;
    long rc = check_size(fd, length);
    if (rc) return rc;
    unsigned char *part = malloc(PART);
    if (!part) return -12;
    for (slot offset = 0; offset < length; offset += PART) {
        slot n = length - offset < PART ? length - offset : PART;
        long count = call(67, fd, (long)part, n, offset, 0);
        if (count != (long)n) {
            rc = count < 0 ? count : -8;
            break;
        }
        digest(part, n, p->bytes + (offset / PART) * DIGEST_BYTES);
    }
    free(part);
    if (!rc) rc = check_size(fd, length);
    if (!rc) *out = bytes;
    return rc;
}
#else
enum { PART = SESSION_IO };
#endif

static long file_length(int fd, int program) {
    unsigned char stat[128] = {0};
    long rc = call(80, fd, (long)stat, 0, 0, 0);
    if (rc) return rc;
    unsigned mode;
    long size;
    memcpy(&mode, stat + 16, sizeof mode);
    memcpy(&size, stat + 48, sizeof size);
    if ((mode & 0170000) != 0100000 || (program && (!(mode & 0111) || (mode & 06000)))) return -13;
    return size >= 0 ? size : -8;
}

static long match_file(const char *path, const unsigned char *expected, long length, int program) {
    long fd = open_linux(CWD, path, 04000, 0);
    if (fd < 0) return fd;
    long size = file_length((int)fd, program);
    long rc = size < 0 ? size : (size == length ? 0 : -8);
    static unsigned char part[PART];
    for (long pos = 0; !rc && pos < size;) {
        long n = size - pos < PART ? size - pos : PART;
        if (call(63, fd, (long)part, n, 0, 0) != n) {
            rc = -8;
            break;
        }
#ifdef BUNDLE
        unsigned char sum[DIGEST_BYTES];
        digest(part, (size_t)n, sum);
        if (memcmp(sum, expected, sizeof sum)) rc = -8;
        expected += sizeof sum;
#else
        if (memcmp(part, expected + pos, n)) rc = -8;
#endif
        pos += n;
    }
    close_linux(fd);
    return rc;
}

#ifdef BUNDLE
static const unsigned char *source_hashes(const struct source *s) {
    slot bytes = (slot)bundle_hash_end - (slot)bundle_hashes;
    slot n = session_hash_bytes(s->size);
    if (!n || s->offset > bytes || s->offset % DIGEST_BYTES || n > bytes - s->offset ||
        !memchr(s->path, 0, sizeof s->path) || s->path[0] != '/') return NULL;
    return bundle_hashes + s->offset;
}

static long verify_source(const struct source *s, int program) {
    const unsigned char *hashes = source_hashes(s);
    return hashes ? match_file(s->path, hashes, (long)s->size, program) : -8;
}

static long identify_program(int fd) {
    long size = file_length(fd, 1);
    if (size < 0) return size;
    if (!session_hash_bytes((slot)size)) return -13;
    static struct packet sums;
    slot bytes = 0;
    for (slot i = 0; i < bundle_count; ++i) {
        const struct program *p = &bundle_programs[i];
        if (p->initial < 2 || p->initial > p->count || p->count > glibc_count ||
            p->objects[0] >= glibc_count) return -8;
        const struct source *source = &bundle_files[p->objects[0]];
        if (source->size != (slot)size) continue;
        const unsigned char *hashes = source_hashes(source);
        if (!hashes) return -8;
        if (!bytes) {
            sums.arg[1] = source->size;
            if (file_digests(fd, &sums, &bytes) || !bytes) return -13;
        }
        if (!memcmp(sums.bytes, hashes, bytes)) return (long)i;
    }
    return -13;
}

static long measured_source(const struct source *, const char *, struct script_command *);

static unsigned char verified[BUNDLE_LIMIT];

static long executable(const char *path) {
    long fd = open_linux(CWD, path, 04000, 0);
    if (fd < 0) return fd;
    long index = identify_program((int)fd);
    close_linux(fd);
    if (index < 0) return index;
    const struct program *p = &bundle_programs[index];
    for (slot j = 1; j < p->count; ++j) {
        slot dependency = p->objects[j];
        if (dependency >= glibc_count) return -8;
        if (j >= p->initial) {
            const struct source *module = &bundle_files[dependency];
            if (measured_source(module, module->path, NULL)) return -13;
            continue;
        }
        if (verified[dependency]) continue;
        if (verify_source(&bundle_files[dependency], dependency == 1)) return -13;
        verified[dependency] = 1;
    }
    for (slot j = 0; j < bundle_extra_count; ++j) {
        if (bundle_extras[j].program != (slot)index) continue;
        const struct source *module = &bundle_extras[j].file;
        if (measured_source(module, module->path, NULL)) return -13;
    }
    return index;
}

static int protected_source(long fd) {
    enum { FSTATFS = 44, READONLY = 1 };
    slot filesystem[16] = {0};
    if (call(FSTATFS, fd, (long)filesystem, 0, 0, 0)) return 0;
#ifdef LINXNU_SESSION_RW
    if (checked.uid) {
        enum { FSTAT = 80, FACCESSAT2 = 439, EMPTY_PATH = 0x1000 };
        unsigned info[32] = {0};
        return filesystem[0] == checked.type && filesystem[7] == checked.root_id &&
               !call(FSTAT, fd, (long)info, 0, 0, 0) && info[6] != checked.uid &&
               call(FACCESSAT2, fd, (long)"", 2, EMPTY_PATH, 0) == -13;
    }
#endif
    return filesystem[10] & READONLY;
}

static long measured_source(const struct source *source, const char *name, struct script_command *command) {
    enum { OPENAT2 = 437, NONBLOCK = 04000, NOFOLLOW = 0400000,
           NO_XDEV = 1, NO_MAGICLINKS = 2, NO_SYMLINKS = 4 };
    const unsigned char *hashes = source_hashes(source);
    if (!hashes) return -8;
    slot how[] = {NONBLOCK | NOFOLLOW, 0, NO_XDEV | NO_MAGICLINKS};
    if (!command && name == source->path && (!strcmp(name, "/usr/lib/libvulkan.so.1") ||
        !strcmp(name, "/usr/lib/libwayland-client.so.0") || !strcmp(name, "/usr/lib/libffi.so.8") ||
        !strcmp(name, "/usr/lib/libstemmer.so.0"))) {
        how[0] = NONBLOCK;
    } else if (!command || !strcmp(name, source->path)) how[2] |= NO_SYMLINKS;
    long fd = call(OPENAT2, CWD, (long)name, (long)how, sizeof how, 0);
    if (fd < 0) return fd;
    static struct packet sums;
    slot bytes = 0;
    sums.arg[1] = source->size;
    int ok = protected_source(fd) &&
             file_length((int)fd, command != NULL) == (long)source->size && !file_digests((int)fd, &sums, &bytes) &&
             bytes == session_hash_bytes(source->size) && !memcmp(sums.bytes, hashes, bytes);
    if (ok && command) {
        unsigned char header[256];
        long n = (long)(source->size < sizeof header ? source->size : sizeof header);
        ok = call(67, fd, (long)header, n, 0, 0) == n && session_script_header(header, (size_t)n, command);
    }
    return close_linux(fd) || !ok ? -13 : 0;
}

static long script_interpreter(const char *path) {
    long index = executable(path);
    if (index < 0 || strcmp(bundle_files[bundle_programs[index].objects[0]].path, path)) return -13;
    return index;
}

static int python_alias_matches(const char *alias, long index) {
    enum { OPENAT2 = 437, NONBLOCK = 04000, NO_XDEV = 1, NO_MAGICLINKS = 2 };
    slot how[] = {NONBLOCK, 0, NO_XDEV | NO_MAGICLINKS};
    long fd = call(OPENAT2, CWD, (long)alias, (long)how, sizeof how, 0);
    if (fd < 0) return 0;
    int ok = protected_source(fd) && identify_program((int)fd) == index;
    return !close_linux(fd) && ok;
}

static int pydoc_modules(void) {
    int found = 0;
    for (slot i = 0; i < bundle_extra_count; ++i) {
        const struct dependency *module = &bundle_extras[i];
        if (module->program != BUNDLE_PYDOC) continue;
        if (measured_source(&module->file, module->file.path, NULL)) return 0;
        if (!strcmp(module->file.path, "/usr/lib/python3.14/pydoc.py")) found = 1;
    }
    return found;
}

static long script_program(struct packet *packet, slot *out) {
    enum { GETCWD = 17 };
    const char *name = (const char *)packet->bytes;
    const char *path = !strncmp(name, "/usr/", 5) ? name + 4 : name;
    const char *base = !strncmp(path, "/bin/", 5) ? path + 5 : !strncmp(path, "/sbin/", 6) ? path + 6 : NULL;
    int relative = !strncmp(name, "./", 2);
    if (relative || !strchr(name, '/')) {
        char cwd[sizeof "/usr/bin"];
        if (call(GETCWD, (long)cwd, sizeof cwd, 0, 0, 0) == sizeof cwd && !memcmp(cwd, "/usr/bin", sizeof cwd))
            base = relative ? name + 2 : name;
    }
    if (!base || strchr(base, '/')) return executable(name);
    for (slot i = 0; i < bundle_extra_count; ++i) {
        const struct dependency *item = &bundle_extras[i];
        if (item->program != BUNDLE_SCRIPT) continue;
        const struct source *source = &item->file;
        if (!source_hashes(source) || strncmp(source->path, "/usr/bin/", 9)) return -8;
        if (strcmp(source->path + 9, base)) continue;
        struct script_command command;
        if (packet->size > sizeof command.path) return -36;
        long rc = measured_source(source, name, &command);
        if (rc) return rc;
        int pydoc = !strcmp(source->path, SESSION_PYDOC);
        if (pydoc != !strcmp(command.interpreter, SESSION_PYTHON)) return -13;
        const char *alias = session_python_alias(&command);
        int env = !strcmp(command.interpreter, "/usr/bin/env");
        long index = env ? script_interpreter(command.interpreter) : 0;
        if (index < 0) return -13;
        if (pydoc || alias) {
            index = script_interpreter(SESSION_PYTHON);
            if (index <= 0 || (alias && !python_alias_matches(alias, index))) return -13;
            if (strcmp(name, source->path) && measured_source(source, source->path, &command)) return -13;
            if (pydoc && !pydoc_modules()) return -13;
            command = (struct script_command){.interpreter = SESSION_PYTHON, .argument = "-ISB"};
            name = source->path;
        } else if (env) {
            if (executable(!strcmp(command.argument, "bash") ? "/usr/bin/bash" : "/usr/bin/sh")) return -13;
        } else if (executable(command.interpreter)) return -13;
        memcpy(command.path, name, strlen(name) + 1);
        memcpy(packet->bytes, &command, sizeof command);
        *out = sizeof command;
        return index;
    }
    return executable(name);
}

#ifdef LINXNU_NIRI_ROOT
static int prepared_executable(struct packet *packet) {
    const char *name = (const char *)packet->bytes;
    if (strncmp(name, "/usr/bin/", 9) || !name[9] || strchr(name + 9, '/')) return 0;
    for (slot i = 0; i < bundle_count + bundle_extra_count; ++i) {
        const struct source *source;
        int script = i >= bundle_count;
        if (script) {
            const struct dependency *extra = &bundle_extras[i - bundle_count];
            if (extra->program != BUNDLE_SCRIPT) continue;
            source = &extra->file;
        } else {
            const struct program *program = &bundle_programs[i];
            if (!program->count || program->objects[0] >= glibc_count) return 0;
            source = &bundle_files[program->objects[0]];
        }
        if (!source_hashes(source) || strcmp(source->path, name)) continue;
        slot how[] = {04000, 0, 5};
        long fd = call(437, CWD, (long)name, (long)how, sizeof how, 0);
        if (fd < 0) return 0;
        unsigned info[32] = {0};
        int ok = !call(80, fd, (long)info, 0, 0, 0) && (info[4] == 0100755 || (script && info[4] == 0100555)) &&
                 info[6] == 0 && protected_source(fd);
        if (close_linux(fd) || !ok) return 0;
        if (script) {
            slot size = 0;
            return script_program(packet, &size) >= 0 && size == sizeof(struct script_command);
        }
        return executable(name) == (long)i;
    }
    return 0;
}

static long check_command(struct packet *p, slot *out) {
    slot i = p->arg[0];
    if (p->size || i > bundle_count + bundle_extra_count) return -22;
    const struct source *source = NULL;
    int script = i >= bundle_count;
    if (!script) {
        const struct program *program = &bundle_programs[i];
        if (!program->count || program->objects[0] >= glibc_count) return -8;
        source = &bundle_files[program->objects[0]];
    } else {
        slot skip = i - bundle_count;
        for (slot j = 0; j < bundle_extra_count; ++j) {
            if (bundle_extras[j].program != BUNDLE_SCRIPT) continue;
            if (!skip) {
                source = &bundle_extras[j].file;
                break;
            }
            --skip;
        }
        if (!source) {
            memset(verified, 0, sizeof verified);
            return skip ? -22 : 1;
        }
    }
    if (!source_hashes(source) || strncmp(source->path, "/usr/bin/", 9)) return -8;
    if (!i) memset(verified, 0, sizeof verified);
    size_t length = strlen(source->path) + 1;
    int matched;
    if (script) {
        slot size = 0;
        p->size = length;
        memcpy(p->bytes, source->path, length);
        matched = script_program(p, &size) >= 0 && size == sizeof(struct script_command);
    } else {
        matched = executable(source->path) == (long)i;
    }
    *out = length;
    memcpy(p->bytes, source->path, length);
    return matched ? 0 : 2;
}
#endif

static int verify_root(void) {
    if (!bundle_count || bundle_count > BUNDLE_LIMIT || glibc_count > BUNDLE_LIMIT ||
        bundle_extra_count > BUNDLE_LIMIT) return -1;
    if (executable("/bin/sh")) {
        fputs("Linux shell or dependency verification failed\n", stderr);
        return -1;
    }
    return 0;
}
#else
static long executable(const char *path) {
#ifndef LINXNU_ROOT
    long rc = call(48, CWD, (long)path, 1, 0, 0);
    if (rc) return rc;
#endif
    long result = match_file(path, elf, (long)end - (long)elf, 1);
#ifdef LINXNU_ROOT
    if (result == -8) return -13;
#endif
    return result;
}

#ifdef LINXNU_ROOT
static int verify_root(void) {
    extern const unsigned char loader[] __asm__("_session_loader");
    extern const unsigned char loader_end[] __asm__("_session_loader_end");
    return executable("/bin/sh") ||
           match_file("/lib/ld-musl-aarch64.so.1", loader, (long)loader_end - (long)loader, 1);
}
#endif
#endif

static long translate_flags(slot flags) {
    return (long)((flags & ~0740000ul) | ((flags & 0140000) << 2) | ((flags & 0600000) >> 2));
}

#ifdef LINXNU_SESSION_CONFIG
static long pond_config = -1;

static struct {
    const char *path;
    int fd;
} config_dirs[] = {{"/run/xdg", -1}, {"/run/fonts", -1}};
enum { CONFIG_DIRS = sizeof config_dirs / sizeof *config_dirs };
int desktop_assets(syscall_fn);

static int inside(const char *path, const char *base) {
    size_t n = strlen(base);
    return !strncmp(path, base, n) && (!path[n] || path[n] == '/');
}

static int session_font(const char *path, const char *base) {
    size_t n = strlen(base);
    return !strncmp(path, base, n) &&
           (inside(path + n, "/fonts/TTF") || inside(path + n, "/licenses/ttf-dejavu"));
}

static int config_index(const char *path) {
    if (!strcmp(path, "/xdg") || !strcmp(path, "/xdg/") ||
        inside(path, "/xdg/niri") || inside(path, "/xdg/quickshell")) return 0;
    if (!strcmp(path, "/fonts") || !strcmp(path, "/fonts/") || !strcmp(path, "/fonts/fonts.conf")) return 1;
    return -1;
}
#endif

static long handle(struct peer *s, struct packet *p, slot *out, int passed) {
    long nr = p->nr, path = (long)p->bytes;
    slot x = p->arg[0], y = p->arg[1], z = p->arg[2];
    const char *name = (const char *)p->bytes;
    int fd = lookup(s, x);
    if (nr == 220) return replicate(s, passed);
    if (passed >= 0) return -22;
    if (nr == 81) return p->size ? -22 : single(nr, 0);
#ifdef LINXNU_SESSION_CONFIG
    if (nr == SESSION_POND_NIRI) {
        if (s != peers || !s->graphical || pond_config < 0) return -13;
        if (x || y || z || !p->size || p->size > 16384 || memchr(name, 0, p->size)) return -22;
        long target = pond_config;
        pond_config = -1;
        long n = call(64, target, path, p->size, 0, 0);
        return close_linux(target) || n != (long)p->size ? -5 : 0;
    }
#endif
#ifdef LINXNU_SESSION_USER
    if (nr == SESSION_WAL_REGION) return p->size ? -22 : wal_region(s, x, fd, y, z);
    if (nr == SESSION_ACCOUNT) {
        if (!account.name || x != (slot)account.uid || p->size) return -13;
        *out = strlen(account.name) + 1;
        memcpy(p->bytes, account.name, *out);
        return 0;
    }
#endif
#ifdef BUNDLE
#ifdef LINXNU_NIRI_ROOT
    if (nr == SESSION_CHECK_COMMAND) return check_command(p, out);
#endif
    if (nr == SESSION_DIGEST) {
        if (fd < 0) return -9;
        if (!s->graphical || !s->digestible[x]) return -13;
        return file_digests(fd, p, out);
    }
#endif
    if (nr == 279) {
        if (x & ~3ul || !p->size || p->size > 250 || p->bytes[p->size - 1] ||
            strlen(name) + 1 != p->size) return -22;
        return remember(s, call(nr, path, x, 0, 0, 0));
    }
    if (nr == 166) {
        int previous = s->mask;
        s->mask = x & 0777;
        return previous;
    }
    if (single(50, s->cwd) || single(166, s->mask) < 0) return -5;
    if (nr == 26) {
        if (p->size || y != 1 || z) return -22;
        return create_watch(s, x);
    }
    if (nr == 27 || nr == 28) {
        if (fd < 0) return -9;
        if (!s->watch[x]) return -22;
        if (nr == 28) return p->size ? -22 : call(nr, fd, y, 0, 0, 0);
        if (!p->size || p->size > SESSION_PATH || p->bytes[p->size - 1] ||
            strlen(name) + 1 != p->size) return -22;
        return call(nr, fd, path, y, 0, 0);
    }
    if (nr == 17 || nr == 113 || nr == 160) {
        slot n = nr == 17 ? y : nr == 113 ? 16 : 390;
        if (!n || n > SESSION_IO) return -22;
        memset(p->bytes, 0, n);
        long rc = nr == 113 ? call(nr, x, path, 0, 0, 0) : call(nr, path, n, 0, 0, 0);
#ifdef LINXNU_SESSION_USER
        if (nr == 160 && !rc && account.nodename[0])
            memcpy(p->bytes + sizeof account.nodename, account.nodename, sizeof account.nodename);
#endif
#ifdef LINXNU_SESSION_CONFIG
        if (nr == 17 && rc > 0 && s->graphical && !strncmp(name, "/run/", 5)) {
            if (session_font(name, "/run/fonts")) memcpy(p->bytes, "/usr/share", 10);
            else if (config_index(name + 4) >= 0) memcpy(p->bytes + 1, "etc", 3);
        }
#endif
        if (rc >= 0) *out = nr == 17 ? (slot)rc : n;
        return rc;
    }
    if (nr == 148 || nr == 150) {
        unsigned ids[3] = {0};
        long rc = call(nr, (long)&ids[0], (long)&ids[1], (long)&ids[2], 0, 0);
        if (!rc) {
#ifdef LINXNU_SESSION_USER
            if (account.name) ids[2] = ids[1];
#endif
            memcpy(p->bytes, ids, sizeof ids);
            *out = sizeof ids;
        }
        return rc;
    }
    if (nr == 158) {
        if ((int)x < 0) return -22;
        long count = single(nr, 0);
        return count && x ? -38 : count;
    }
    if (nr >= 172 && nr <= 178) return single(nr, 0);
    if (nr == 54 || nr == 55) {
        unsigned uid = (unsigned)y, gid = nr == 54 ? (unsigned)(y >> 32) : (unsigned)z;
        if ((uid != (unsigned)-1 && uid != single(175, 0)) ||
            (gid != (unsigned)-1 && gid != single(177, 0))) return -1;
        if (nr == 55) return fd < 0 ? -9 : call(nr, fd, uid, gid, 0, 0);
    }
    if (nr == 36 || nr == 37 || nr == 38 || nr == 276) {
        if (p->size < 2 || p->size > 2 * SESSION_PATH || p->bytes[p->size - 1]) return -22;
        slot first = strlen(name) + 1;
        if (first >= p->size || first > SESSION_PATH || p->size - first > SESSION_PATH ||
            strlen(name + first) + first + 1 != p->size) return -22;
        long from = (int)x == CWD ? CWD : fd;
        long to = (int)y == CWD ? CWD : lookup(s, y);
        if (from == -1 || to == -1) return -9;
        if (nr == 36) return call(nr, path, to, path + first, 0, 0);
        return call(nr, from, path, to, path + first, z);
    }
    if (nr == 88) {
        if (p->size < 32 || p->size > SESSION_PATH + 32 ||
            (p->size > 32 && (p->bytes[p->size - 1] || strlen(name + 32) + 33 != p->size))) return -22;
        long base = (int)x == CWD ? CWD : fd;
        if (base == -1) return -9;
        return call(nr, base, p->size > 32 ? path + 32 : 0, y ? path : 0, z, 0);
    }
    if (nr == 34 || nr == 35 || nr == 43 || nr == 45 || nr == 48 || nr == 49 || nr == 53 ||
        nr == 54 || nr == 56 || nr == 78 || nr == 79 || nr == 221 || nr == 291 ||
        nr == 437 || nr == 439 || nr == 452) {
        if (!p->size || p->size > SESSION_PATH || p->bytes[p->size - 1] ||
            strlen(name) + 1 != p->size) return -22;
        long dir = (int)x == CWD || *name == '/' ? CWD : fd;
        if (dir == -1) return -9;
        if (nr == 221) {
#ifdef BUNDLE
            return script_program(p, out);
#else
            return executable(name);
#endif
        }
#ifdef LINXNU_SESSION_CONFIG
        int config = s->graphical && !strncmp(name, "/etc/", 5) ? config_index(name + 4) : -1;
        if (s->graphical && session_font(name, "/usr/share")) config = 1;
        if (config >= 0) {
            dir = config_dirs[config].fd;
            if (dir < 0 || strstr(name, "/.") || strstr(name, "//")) return -13;
            if (nr == 45) return -30;
            name += strlen(config_dirs[config].path);
            name = name[0] && name[1] ? name + 1 : ".";
            path = (long)name;
        }
#endif
        if (nr == 49) return replace_directory(s, open_linux(dir, name, DIRECTORY, 0));
        if (nr == 43) {
            slot info[15] = {0};
            long rc;
            if (dir == CWD) rc = call(nr, path, (long)info, 0, 0, 0);
            else {
                long target = open_linux(dir, name, 010000000, 0);
                if (target < 0) return target;
                rc = call(44, target, (long)info, 0, 0, 0);
                if (close_linux(target)) return -5;
            }
            if (!rc) {
                memcpy(p->bytes, info, sizeof info);
                *out = sizeof info;
            }
            return rc;
        }
        if (nr == 45) return call(nr, path, y, 0, 0, 0);
        if (nr == 54) return call(nr, dir, path, (unsigned)y, y >> 32, z);
        if (nr == 452) return call(nr, dir, path, y & 0777, z, 0);
        if (nr == 437) {
            if ((long)x != CWD || *p->bytes != '/' || (y != 04000 && y != DIRECTORY) || z != 5) return -22;
            slot how[] = {y, 0, z};
            long token = remember(s, call(nr, dir, path, (long)how, sizeof how, 0));
            if (token >= 0 && y == 04000) s->digestible[token] = 1;
            return token;
        }
        if (nr == 56) {
            if (y & ~(slot)(3 | 64 | 128 | 256 | 512 | 1024 | 2048 | 040000 |
                             0100000 | 0200000 | 0400000 | 01000000 | CLOEXEC_LINUX |
                             010000000)) return -22;
            long token = remember(s, open_linux(dir, name, translate_flags(y & ~CLOEXEC_LINUX), z & 0777));
#ifdef LINXNU_SESSION_USER
            if (token >= 0) s->wal[token] = wal_open(lookup(s, token), name, y);
#endif
#if defined(LINXNU_ROOT) && defined(LINXNU_THREADS)
            if (token >= 0 && !(y & (3 | 010000000))) {
                long rc = snapshot_open(s, (int)token);
                if (rc) {
                    close_handle(s, (int)token);
                    return rc;
                }
            }
#endif
            return token;
        }
        if (nr == 48 || nr == 439) {
            long rc = call(nr, dir, path, y, z, 0);
#if defined(BUNDLE) && defined(LINXNU_NIRI_ROOT)
            if (rc == -13 && y == 1 && (nr == 48 || z == 0 || z == 512) &&
                dir == CWD && prepared_executable(p)) return 0;
#endif
            return rc;
        }
        if (nr == 34 || nr == 35 || nr == 53)
            return call(nr, dir, path, y, z, 0);
        unsigned char buf[SESSION_PATH] = {0};
        if (nr == 78) {
            if (!y || y > sizeof buf) return -22;
            long rc = call(nr, dir, path, (long)buf, y, 0);
            if (rc > 0 && (slot)rc <= y) {
                memcpy(p->bytes, buf, rc);
                *out = rc;
            }
            return rc;
        }
        long rc = nr == 79 ? call(nr, dir, path, (long)buf, y, 0) :
                             call(nr, dir, path, y, z, (long)buf);
        if (!rc) {
            *out = nr == 79 ? 128 : 256;
            memcpy(p->bytes, buf, *out);
        }
        return rc;
    }
    if (fd < 0) return -9;
    struct proc_snapshot *data = s->snapshots[x];
    switch (nr) {
    case 13: return p->size || y || z ? -22 : call(nr, fd, 0, 0, 0, 0);
    case 23: {
        long token = remember(s, single(23, fd));
        if (token >= 0) {
            s->snapshots[token] = share_snapshot(data);
            s->watch[token] = share_watch(s->watch[x]);
#ifdef LINXNU_SESSION_USER
            s->wal[token] = wal_share(s->wal[x]);
#endif
        }
        return token;
    }
    case 25: {
        if (s->watch[x]) {
            if (y == 3) return s->watch[x]->flags;
            if (y != 4 || (z & ~04000ul)) return -22;
            s->watch[x]->flags = (int)z;
            return 0;
        }
        if (y == 5 || y == 6) {
            if (p->size != SESSION_FLOCK) return -22;
            memset(p->bytes + 24, 0, 4);
            long rc = call(nr, fd, y == 5 ? 36 : 37, path, 0, 0);
            if (!rc && y == 5) *out = SESSION_FLOCK;
#ifdef LINXNU_SESSION_USER
            if (!rc && y == 6) wal_lock(s->wal[x], p->bytes);
#endif
            return rc;
        }
        if ((y != 3 && y != 4) || p->size) return -22;
        long flags = call(nr, fd, 3, 0, 0, 0);
        if (flags < 0 || y == 3) return flags < 0 ? flags : translate_flags(flags);
        const slot mutable = 02000 | 04000;
        if (z & ~(mutable | (slot)translate_flags(flags))) return -22;
        return call(nr, fd, 4, ((slot)flags & ~mutable) | (z & mutable), 0, 0);
    }
    case 29: {
        if (!s->watch[x] || y != 0x541b || p->size) return -25;
        int bytes = 0;
        long rc = call(nr, fd, y, (long)&bytes, 0, 0);
        if (!rc) {
            memcpy(p->bytes, &bytes, sizeof bytes);
            *out = sizeof bytes;
        }
        return rc;
    }
    case 46: {
        long rc = call(nr, fd, y, 0, 0, 0);
#ifdef LINXNU_SESSION_USER
        struct wal_handle *handle = s->wal[x];
        if (!rc && handle && handle->lock == WAL_EXCLUSIVE && (y == 0 || y == 3)) {
            wal_reset(handle->index);
            handle->index->initialized = 1;
        }
#endif
        return rc;
    }
    case 50: return replace_directory(s, single(23, fd));
    case 52: return call(nr, fd, y & 0777, 0, 0, 0);
    case 57: return close_handle(s, (int)x);
    case 62: {
        if (!data) return call(nr, fd, y, z, 0, 0);
        long pos = (long)y;
        if (z > 1 || (z && __builtin_add_overflow((long)data->offset, pos, &pos)) || pos < 0)
            return -22;
        data->offset = (slot)pos;
        return pos;
    }
    case 61: case 63: case 67: {
        if (data && nr != 61) return snapshot_read(data, p, out);
        if (y > SESSION_IO) return -22;
        long rc = call(nr, fd, path, y, nr == 67 ? z : 0, 0);
        if (rc > 0 && (slot)rc <= y) *out = rc;
        return rc;
    }
    case 64: case 68: return call(nr, fd, path, p->size, nr == 68 ? z : 0, 0);
    case 44: case 80: {
        memset(p->bytes, 0, 128);
        long rc = call(nr, fd, path, 0, 0, 0);
        if (!rc) *out = nr == 44 ? 120 : 128;
        return rc;
    }
    case 82: case 83: case 267: return single(nr, fd);
    default: return -38;
    }
}

#ifdef LINXNU_SESSION_RW
static int modified(const struct packet *p) {
    switch (p->nr) {
    case 34: case 35: case 36: case 37: case 38: case 45: case 46: case 52:
    case 53: case 54: case 55: case 64: case 68: case 88: case 276: case 452:
        return 1;
    case 56:
        return !!(p->arg[1] & (64 | 512));
    default:
        return 0;
    }
}

static int writeback_wait(int *timeout) {
    if (!checked.dirty) return 0;
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) return -1;
    long now = ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
    if (!checked.deadline) checked.deadline = now + 2000;
    if (now < checked.deadline) {
        *timeout = (int)(checked.deadline - now);
        return 0;
    }
    if (single(267, checked.volume)) return -1;
    checked.dirty = checked.deadline = 0;
    if (!checked.reported) {
        fputs("Linux background syncfs complete\n", stderr);
        checked.reported = 1;
    }
    return 0;
}
#endif

static int serve(struct peer *s) {
    const size_t header = offsetof(struct packet, bytes);
    if (!s->packet && !(s->packet = malloc(sizeof *s->packet))) return -1;
    unsigned char *result = (unsigned char *)s->packet + header - sizeof(struct reply);
    if (!s->pending) {
        if (s->used < header) {
            int rc = receive_part(s, header);
            if (rc <= 0) return rc;
        }
        if (s->packet->size > SESSION_IO) return -1;
        if (s->used < header + s->packet->size) {
            int rc = receive_part(s, header + s->packet->size);
            if (rc <= 0) return rc;
        }
        struct reply reply = {0};
        reply.result = handle(s, s->packet, &reply.size, s->received - 1);
#ifdef LINXNU_SESSION_RW
        if (checked.uid && reply.result >= 0 && modified(s->packet)) checked.dirty = 1;
#endif
        if (s->received && reply.result < 0) close(s->received - 1);
        s->received = 0;
        if (watches && signal_watches(s->packet->nr == 63)) return -1;
        if (reply.size > SESSION_IO) return -1;
        memcpy(result, &reply, sizeof reply);
        s->pending = sizeof reply + reply.size;
        s->used = 0;
    }
    ssize_t n = session_send(s->channel, result + s->used, s->pending, s->outgoing - 1, MSG_DONTWAIT);
    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return 0;
    if (n <= 0) return -1;
    if (s->outgoing) close(s->outgoing - 1);
    s->outgoing = 0;
    s->pending -= (size_t)n;
    s->used = s->pending ? s->used + (size_t)n : 0;
    return 0;
}

static int end_peers(int status) {
    for (int i = 0; i < SESSION_PEERS; ++i)
        if (discard(&peers[i])) status = -1;
    return status;
}

static int poll_peers(void) {
    struct pollfd watches[SESSION_PEERS + 2];
    for (;;) {
        int count = 0;
        for (int i = 0; i < SESSION_PEERS; ++i) {
            watches[i] = (struct pollfd){peers[i].channel, peers[i].pending ? POLLOUT : POLLIN, 0};
            if (peers[i].channel >= 0) count++;
        }
        if (!count) return 0;
        int timeout = -1, size = SESSION_PEERS;
#ifdef LINXNU_SESSION_RW
        if (atomic_load(&stopping)) return end_peers(checked.uid ? 0 : -1);
        watches[size++] = (struct pollfd){stop_input, POLLIN, 0};
        if (checked.uid) {
            if (writeback_wait(&timeout)) return end_peers(-1);
            watches[size++] = (struct pollfd){checked.owner, POLLIN, 0};
        }
#endif
        int rc = poll(watches, size, timeout);
        if (rc < 0 && errno == EINTR) continue;
        if (rc < 0) return end_peers(-1);
        if (!rc) continue;
#ifdef LINXNU_SESSION_RW
        if (atomic_load(&stopping)) return end_peers(checked.uid ? 0 : -1);
        if (watches[SESSION_PEERS].revents) return end_peers(-1);
        if (checked.uid && watches[SESSION_PEERS + 1].revents) {
            char byte;
            ssize_t n = session_receive(checked.owner, &byte, 1, NULL, MSG_DONTWAIT);
            return end_peers(n == 0 ? 0 : -1);
        }
#endif
        for (int i = 0; i < SESSION_PEERS; ++i) {
#ifdef LINXNU_SESSION_RW
            if (atomic_load(&stopping)) break;
#endif
            if (watches[i].revents && peers[i].channel == watches[i].fd && serve(&peers[i]) < 0) {
                if (discard(&peers[i]) || signal_watches(0)) return end_peers(-1);
            }
        }
    }
}

static int serve_processes(int (*child)(int), const int *channels) {
    for (int i = 0; i < SESSION_PEERS; ++i) peers[i].channel = peers[i].cwd = -1;
    signal(SIGPIPE, SIG_IGN);
    int pair[2];
    if (!channels && socketpair(AF_UNIX, SOCK_STREAM, 0, pair)) return -1;
    int count = channels ? DESKTOP_PEERS : 1;
    for (int i = 0; i < count; ++i) {
        peers[i].channel = channels ? channels[i] : pair[0];
        peers[i].graphical = channels && i < 2;
        peers[i].mask = 0022;
        peers[i].cwd = (int)open_linux(CWD, ".", DIRECTORY, 0);
        if (peers[i].cwd < 0) {
            for (int j = 0; j <= i; ++j) discard(&peers[j]);
            if (!channels) close(pair[1]);
            return -1;
        }
    }
    if (channels) return poll_peers();
    pid_t pid = fork();
    if (pid == 0) {
        close(pair[0]);
        _exit(child(pair[1]));
    }
    close(pair[1]);
    if (pid < 0) { discard(&peers[0]); return -1; }
    int rc = poll_peers();
    int status;
    pid_t done;
    do done = waitpid(pid, &status, 0); while (done < 0 && errno == EINTR);
    if (rc || done != pid || !WIFEXITED(status)) return -1;
    return WEXITSTATUS(status);
}

#ifdef LINXNU_ROOT
enum {
    MOUNT = 40, UMOUNT = 39, MKNODAT = 33, MKDIRAT = 34, UNLINKAT = 35,
    OPENAT2 = 437, GETEUID = 175, UMASK = 166, FCHMODAT = 53, REMOVE_DIRECTORY = 0x200,
    READ_ONLY = 1, NO_SUID = 2, NO_DEV = 4, NO_EXEC = 8, REMOUNT = 32,
    NO_ATIME = 1024, BIND = 4096, SAFE = NO_SUID | NO_EXEC | NO_ATIME,
    NO_SYMLINKS = 4
};

struct runtime {
    const char *paths[12];
    unsigned count;
};

static int attach(struct runtime *fs, const char *from, const char *path, const char *type,
                  long flags) {
    if (fs->count == sizeof fs->paths / sizeof *fs->paths ||
        call(MOUNT, (long)from, (long)path, (long)type, flags, 0)) return -1;
    fs->paths[fs->count++] = path;
    return 0;
}

static int read_only(const char *path, long flags) {
    return call(MOUNT, 0, (long)path, 0, BIND | REMOUNT | READ_ONLY | flags, 0) != 0;
}

#if defined(LINXNU_NIRI_ROOT) && !defined(LINXNU_TEST_HOME)
static int directory_mounts(void) {
    enum { LIMIT = 65536 };
    long source = open_linux(CWD, "/run/proc/self/mountinfo", 0, 0);
    if (source < 0) return -1;
    char *data = malloc(LIMIT);
    long length = 0;
    while (data && length < LIMIT) {
        long n = call(63, source, (long)(data + length), LIMIT - length, 0, 0);
        if (n < 0 || n > LIMIT - length) { length = 0; break; }
        if (!n) break;
        length += n;
    }
    if (close_linux(source) || !length || length == LIMIT || data[length - 1] != '\n') {
        free(data);
        return -1;
    }
    data[length] = 0;
    long fd = -1;
    if (!call(MKDIRAT, CWD, (long)"/proc/self", 0555, 0, 0))
        fd = open_linux(CWD, "/proc/self/mountinfo", 0301, 0444);
    unsigned roots = 0;
    char *state;
    int failed = fd < 0;
    for (char *row = strtok_r(data, "\n", &state); !failed && row; row = strtok_r(NULL, "\n", &state)) {
        unsigned id, parent, major, minor;
        char target[64], flags[96], type[16], mode[3], line[320];
        char *separator = strstr(row, " - ");
        if (!separator || sscanf(row, "%u %u %u:%u %*s %63s %95[a-z,]",
            &id, &parent, &major, &minor, target, flags) != 6 ||
            sscanf(separator + 3, "%15s %*s %2s", type, mode) != 2 ||
            (strcmp(mode, "ro") && strcmp(mode, "rw"))) continue;
        if (!strcmp(target, "/") && (!strcmp(type, "ext4") || !strcmp(type, "btrfs"))) ++roots;
        else if ((strcmp(type, "btrfs") || strcmp(target, "/home")) &&
                 (strcmp(type, "ramfs") || (strcmp(target, "/tmp") && strcmp(target, "/run") &&
                  strcmp(target, "/dev") && strcmp(target, "/dev/shm")))) continue;
        int len = snprintf(line, sizeof line, "%u %u %u:%u / %s %s - %s %u:%u %s\n",
                           id, parent, major, minor, target, flags, type, major, minor, mode);
        failed = len <= 0 || len >= (int)sizeof line || call(64, fd, (long)line, len, 0, 0) != len;
    }
    free(data);
    return fd < 0 || close_linux(fd) || failed || roots != 1;
}
#endif

static int proc_files(struct runtime *fs) {
    static const char *paths[] = {"/proc/version", "/proc/uptime", "/proc/meminfo", "/proc/filesystems"};
    const char *source = "/run/proc";
    if (call(MKDIRAT, CWD, (long)source, 0700, 0, 0) ||
        call(MOUNT, (long)"proc", (long)source, (long)"proc", SAFE | NO_DEV | READ_ONLY, 0))
        return -1;
    int status = 0;
#if defined(LINXNU_NIRI_ROOT) && !defined(LINXNU_TEST_HOME)
    status = directory_mounts();
#endif
    for (unsigned i = 0; i < sizeof paths / sizeof *paths; i++) {
        const char *path = paths[i];
        char name[64];
        int n = snprintf(name, sizeof name, "/run%s", path);
        long fd = open_linux(CWD, path, 0301, 0444);
        if (fd < 0 || close_linux(fd) || n < 0 || n >= (int)sizeof name ||
            attach(fs, name, path, NULL, BIND) || read_only(path, SAFE | NO_DEV)) {
            status = -1;
            break;
        }
    }
    if (call(UMOUNT, (long)source, 0, 0, 0, 0) ||
        call(UNLINKAT, CWD, (long)source, REMOVE_DIRECTORY, 0, 0)) return -1;
#ifdef LINXNU_THREADS
    for (int i = 0; !status && i < THREAD_RESOURCES; ++i) {
        slot stat[16] = {0};
        if (call(79, CWD, (long)resources[i].path, (long)stat, 0, 0)) return -1;
        resources[i].dev = stat[0];
        resources[i].ino = stat[1];
    }
#endif
    return status || read_only("/proc", SAFE | NO_DEV);
}

static int ram_directory(struct runtime *fs, const char *path, long flags, long mode) {
    slot how[] = {DIRECTORY, 0, NO_SYMLINKS};
    long fd = call(OPENAT2, CWD, (long)path, (long)how, sizeof how, 0);
    return fd < 0 || close_linux(fd) || attach(fs, "ramfs", path, "ramfs", flags) ||
           call(FCHMODAT, CWD, (long)path, mode, 0, 0);
}

#ifdef LINXNU_NIRI_ROOT
static int session_cursor(struct runtime *fs) {
    const char *root = "/run/icons";
    return call(MKDIRAT, CWD, (long)root, 0755, 0, 0) ||
           ram_directory(fs, root, SAFE | NO_DEV, 0755) ||
           session_cursors(kernel) || read_only(root, SAFE | NO_DEV);
}
#endif

#ifdef LINXNU_SESSION_USER
enum { SETRESUID = 147, SETRESGID = 149, SETGROUPS = 159, FCHOWNAT = 54, NO_XDEV = 1 };

static long account_id(const char *s) {
    if (!*s || (s[0] == '0' && s[1]) || strlen(s) > 10 || s[strspn(s, "0123456789")]) return -1;
    long id = strtol(s, NULL, 10);
    return id >= UINT32_MAX ? -1 : id;
}

static int login_shell(const char *path) {
    if (!strncmp(path, "/usr/", 5)) path += 4;
    return !strcmp(path, "/bin/bash") || !strcmp(path, "/bin/fish") || !strcmp(path, "/bin/zsh") ||
           !strcmp(path, "/bin/sh") || !strcmp(path, "/bin/dash");
}

static int account_records(char *data) {
    enum { FIRST = 1000, LAST = 60000 };
    unsigned char seen[(LAST + 8) / 8] = {0};
    while (*data) {
        char *line = strsep(&data, "\n");
        if (!data || !*line) return -1;
        char *fields[7];
        for (unsigned i = 0; i < 7; ++i) {
            fields[i] = strsep(&line, ":");
            if (!fields[i]) return -1;
        }
        if (line || !*fields[0]) return -1;
        long uid = account_id(fields[2]), gid = account_id(fields[3]);
        if (uid < 0 || gid < 0) return -1;
        int selected = !strcmp(fields[0], account.name);
        if (uid >= FIRST && uid <= LAST) {
            unsigned bit = 1u << (uid % 8);
            if ((seen[uid / 8] & bit) && (selected || uid == account.uid)) return -1;
            seen[uid / 8] |= bit;
        }
        if (!selected) continue;
        if (account.uid || uid < FIRST || uid > LAST || !gid || gid > LAST ||
            strcmp(fields[5], account.home) || !login_shell(fields[6])) return -1;
        account.uid = uid;
        account.gid = gid;
    }
    return account.uid ? 0 : -1;
}

static int read_account(void) {
    slot how[] = {04000, 0, NO_XDEV | NO_SYMLINKS};
    long fd = call(OPENAT2, CWD, (long)"/etc/passwd", (long)how, sizeof how, 0);
    if (fd < 0) return -1;
    long size = file_length((int)fd, 0);
    char *data = size > 0 && size <= (1 << 20) ? malloc(size + 1) : NULL;
    int status = -1;
    if (data && call(67, fd, (long)data, size, 0, 0) == size && !memchr(data, 0, size)) {
        data[size] = 0;
        status = account_records(data);
    }
    free(data);
    return close_linux(fd) || status;
}

static int valid_nodename(const char *name, size_t length) {
    size_t label = 0;
    for (size_t i = 0; i < length; ++i) {
        char c = name[i];
        if (c == '.') {
            if (!label || name[i - 1] == '-') return 0;
            label = 0;
        } else {
            if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                  (c == '-' && label)) || ++label > 63) return 0;
        }
    }
    return label && name[length - 1] != '-';
}

static void read_nodename(void) {
    const char *path = "/etc/hostname";
    slot how[] = {010000000, 0, NO_XDEV | NO_SYMLINKS};
    slot info[16] = {0}, current[16] = {0};
    memset(account.nodename, 0, sizeof account.nodename);
    long fd = call(OPENAT2, CWD, (long)path, (long)how, sizeof how, 0);
    if (fd < 0) return;
    long rc = call(80, fd, (long)info, 0, 0, 0);
    size_t size = info[6];
    if (close_linux(fd) || rc || (info[2] & 0170026) != 0100004 || (info[2] >> 32) != 1 ||
        (unsigned)info[3] || !size || size > sizeof account.nodename) return;
    how[0] = 04000;
    fd = call(OPENAT2, CWD, (long)path, (long)how, sizeof how, 0);
    if (fd < 0) return;
    char name[sizeof account.nodename];
    int ok = !call(80, fd, (long)current, 0, 0, 0) && !memcmp(info, current, 7 * sizeof(slot)) &&
             call(67, fd, (long)name, size, 0, 0) == (long)size;
    if (close_linux(fd) || !ok) return;
    if (name[size - 1] == '\n') --size;
    if (size < sizeof account.nodename && valid_nodename(name, size)) memcpy(account.nodename, name, size);
}

static long open_home(slot flags, int *split) {
    slot how[] = {DIRECTORY, 0, NO_XDEV | NO_SYMLINKS};
    long parent = call(OPENAT2, CWD, (long)"/home", (long)how, sizeof how, 0);
    if (split) *split = parent == -18;
    if (parent == -18) {
        how[2] = NO_SYMLINKS;
        parent = call(OPENAT2, CWD, (long)"/home", (long)how, sizeof how, 0);
    }
    if (parent < 0) return -1;
    how[2] = flags | NO_SYMLINKS;
    long fd = call(OPENAT2, parent, (long)account.name, (long)how, sizeof how, 0);
    if (!close_linux(parent)) return fd;
    if (fd >= 0) close_linux(fd);
    return -1;
}

#ifdef LINXNU_TEST_HOME
static int prepare_test_home(struct runtime *fs) {
    if (strcmp(account.name, "linxnu") || account.uid != 1100 || account.gid != 1101) return -1;
    int split;
    long fd = open_home(NO_XDEV, &split);
    if (fd < 0) return -1;
    unsigned stat[32] = {0};
    long rc = call(80, fd, (long)stat, 0, 0, 0);
    if (!rc && (stat[6] != account.uid || stat[7] != account.gid || (stat[4] & 07777) != 0700)) {
        rc = call(55, fd, account.uid, account.gid, 0, 0) || call(52, fd, 0700, 0, 0, 0);
    }
    if (close_linux(fd) || rc || attach(fs, account.home, account.home, NULL, BIND) ||
        (split && read_only("/home", SAFE | NO_DEV)) || read_only("/", SAFE | NO_DEV)) return -1;
    fd = open_home(0, NULL);
    if (fd < 0) return -1;
    unsigned bound[32] = {0};
    rc = call(80, fd, (long)bound, 0, 0, 0);
    return close_linux(fd) || rc || memcmp(stat, bound, 16) || (bound[4] & 07777) != 0700 ||
           bound[6] != account.uid || bound[7] != account.gid;
}
#elif defined(LINXNU_SESSION_RW)
int session_approve_mount(int owner) {
    struct pollfd live[] = {{owner, POLLIN, 0}, {stop_input, POLLIN, 0}};
    if (!account.uid || !account.gid || checked.uid || !checked.type || watches ||
        single(GETEUID, 0) || single(177, 0) || owner < 3 || atomic_load(&stopping)) return -1;
    int rc;
    do rc = poll(live, 2, -1); while (rc < 0 && errno == EINTR && !atomic_load(&stopping));
    char byte;
    if (rc != 1 || live[0].revents != POLLIN || session_receive(owner, &byte, 1, NULL, MSG_DONTWAIT) != 1 ||
        byte != 'W' || poll(live, 2, 0) || atomic_load(&stopping)) return -1;
    checked.owner = owner;
    checked.uid = account.uid;
    checked.gid = account.gid;
    account.uid = account.gid = 0;
    memset(verified, 0, sizeof verified);
    return 0;
}

static int check_account_mounts(long home) {
    enum { STATFS = 43, FSTATFS = 44, FACCESSAT = 48, FSTAT = 80, CAPGET = 90 };
    unsigned header[] = {0x20080522, 0}, capabilities[6] = {0}, info[32] = {0};
    slot root[16] = {0}, personal[16] = {0}, inode;
    slot mask = NO_SUID | NO_DEV | NO_EXEC | READ_ONLY;
    slot required = checked.uid ? mask & ~(slot)READ_ONLY : mask;
    if (call(CAPGET, (long)header, (long)capabilities, 0, 0, 0) || capabilities[0] || capabilities[3] ||
        call(FSTAT, home, (long)info, 0, 0, 0) || info[6] != account.uid || (info[4] & 0700) != 0700 ||
        call(FACCESSAT, home, (long)".", checked.uid ? 7 : 5, 0, 0) ||
        call(STATFS, (long)"/", (long)root, 0, 0, 0) || call(FSTATFS, home, (long)personal, 0, 0, 0) ||
        (root[0] != 0xef53 && root[0] != 0x9123683e) || personal[0] != root[0] ||
        (root[10] & mask) != required || (personal[10] & mask) != required) return -1;
    memcpy(&inode, info + 2, sizeof inode);
    if (checked.uid)
        return checked.uid != account.uid || checked.gid != account.gid || checked.type != root[0] ||
               checked.root_id != root[7] || checked.home_id != personal[7] || checked.inode != inode;
    checked.type = root[0];
    checked.root_id = root[7];
    checked.home_id = personal[7];
    checked.inode = inode;
    return 0;
}
#endif

static int enter_account(void) {
    long uid = account.uid, gid = account.gid;
    if (call(FCHOWNAT, CWD, (long)"/tmp/fontconfig", uid, gid, 0) ||
        single(SETGROUPS, 0) || call(SETRESGID, gid, gid, 0, 0, 0) ||
        call(SETRESUID, uid, uid, 0, 0, 0) || single(158, 0) ||
        single(174, 0) != uid || single(175, 0) != uid ||
        single(176, 0) != gid || single(177, 0) != gid) return -1;
#ifdef LINXNU_TEST_HOME
    long home = open_home(0, NULL);
#else
    long home = open_home(NO_XDEV, NULL);
#endif
    if (home < 0) return -1;
#ifdef LINXNU_SESSION_RW
    if (check_account_mounts(home)) {
        fputs("Linux account or mount verification failed\n", stderr);
        close_linux(home);
        return -1;
    }
#elif !defined(LINXNU_PERSISTENCE)
    enum { FSTATFS = 44, READONLY = 1 };
    slot filesystem[16] = {0};
    if (call(FSTATFS, home, (long)filesystem, 0, 0, 0) || !(filesystem[10] & READONLY)) {
        close_linux(home);
        return -1;
    }
#endif
    long rc = single(50, home);
    return close_linux(home) || rc;
}
#endif

static int runtime_setup(struct runtime *fs) {
    char path[64];
    long uid = single(GETEUID, 0);
#ifdef LINXNU_SESSION_USER
    if (account.name) {
        if (uid || read_account()) return -1;
        uid = account.uid;
    }
#endif
    int n = snprintf(path, sizeof path, "/run/user/%ld", uid);
    return uid < 0 || n < 0 || n >= (int)sizeof path ||
           ram_directory(fs, "/tmp", SAFE | NO_DEV, 01777) ||
           ram_directory(fs, "/run", SAFE | NO_DEV, 0755) ||
           ram_directory(fs, "/dev", SAFE, 0755) ||
           ram_directory(fs, "/proc", SAFE | NO_DEV, 0755) ||
           call(MKDIRAT, CWD, (long)"/run/user", 0755, 0, 0) ||
           call(MKDIRAT, CWD, (long)path, 0700, 0, 0) ||
#ifdef LINXNU_SESSION_USER
           (account.name && call(FCHOWNAT, CWD, (long)path, uid, account.gid, 0)) ||
#endif
           call(MKNODAT, CWD, (long)"/dev/null", 020666, 0x103, 0) ||
           call(MKNODAT, CWD, (long)"/dev/zero", 020666, 0x105, 0) ||
           call(MKDIRAT, CWD, (long)"/dev/shm", 01777, 0, 0) ||
           ram_directory(fs, "/dev/shm", SAFE | NO_DEV, 01777) ||
           read_only("/dev", SAFE) || proc_files(fs);
}

#ifdef LINXNU_SESSION_CONFIG
static int session_config(struct runtime *fs) {
    for (int i = 0; i < CONFIG_DIRS; ++i) {
        const char *path = config_dirs[i].path;
        if (call(MKDIRAT, CWD, (long)path, 0755, 0, 0) ||
            ram_directory(fs, path, SAFE | NO_DEV, 0755)) return -1;
    }
    if (desktop_assets(kernel)) return -1;
#ifdef LINXNU_SESSION_USER
    if (account.name) {
        pond_config = open_linux(CWD, SESSION_POND_CONFIG, 0301, 0444);
        if (pond_config < 0) return -1;
    }
#endif
    for (int i = 0; i < CONFIG_DIRS; ++i) {
        const char *path = config_dirs[i].path;
        if (read_only(path, SAFE | NO_DEV)) return -1;
        config_dirs[i].fd = (int)open_linux(CWD, path, DIRECTORY, 0);
        if (config_dirs[i].fd < 0) return -1;
    }
    return 0;
}
#endif

static int runtime_session(int (*child)(int), const int *channels) {
#if defined(LINXNU_SESSION_USER) && defined(LINXNU_PERSISTENCE)
    if (!channels || !account.name) return -1;
#endif
#ifndef LINXNU_SESSION_RW
    if (verify_root()) return -1;
#endif
    struct runtime fs = {0};
    int result = -1;
    long mask = single(UMASK, 0);
    if (mask < 0) return -1;
    int status = runtime_setup(&fs);
#ifdef LINXNU_NIRI_ROOT
    if (!status && channels) status = session_cursor(&fs);
#endif
    if (!status && channels) status = call(MKDIRAT, CWD, (long)"/tmp/fontconfig", 0700, 0, 0) != 0;
    if (!status && channels) status = call(MKDIRAT, CWD, (long)"/tmp/.X11-unix", 01777, 0, 0) != 0;
#ifdef LINXNU_SESSION_CONFIG
    if (!status && channels) status = session_config(&fs);
#endif
#ifdef LINXNU_SESSION_USER
#ifdef LINXNU_TEST_HOME
    if (!status && prepare_test_home(&fs)) status = -1;
#endif
    int enter = !status && channels && account.name;
    if (enter) status = enter_account();
    if (enter && !status) read_nodename();
#endif
#ifdef LINXNU_SESSION_RW
    if (!status && verify_root()) status = -1;
    checked.volume = -1;
    if (!status && checked.uid && (checked.volume = open_linux(CWD, "/", DIRECTORY, 0)) < 0) status = -1;
#endif
    if (single(UMASK, mask) >= 0 && !status) result = serve_processes(child, channels);
#ifdef LINXNU_SESSION_RW
    if (checked.volume >= 0 && close_linux(checked.volume)) result = -1;
    if (checked.uid && close(checked.owner)) result = -1;
#endif
#ifdef LINXNU_SESSION_USER
    if (enter && (single(SETRESUID, 0) || single(SETRESGID, 0))) result = -1;
#endif
#ifdef LINXNU_SESSION_CONFIG
    if (pond_config >= 0 && close_linux(pond_config)) result = -1;
    pond_config = -1;
    for (int i = 0; i < CONFIG_DIRS; ++i) {
        if (config_dirs[i].fd >= 0 && close_linux(config_dirs[i].fd)) result = -1;
        config_dirs[i].fd = -1;
    }
#endif
    if (single(49, (long)"/")) result = -1;
    while (fs.count) {
        const char *path = fs.paths[--fs.count];
        if (call(UMOUNT, (long)path, 0, 0, 0, 0)) result = -1;
    }
    return result;
}
#endif

int session_server(syscall_fn service, int (*child)(int), const int *channels) {
    kernel = service;
#ifdef LINXNU_ROOT
    long saved = open_linux(CWD, "/", DIRECTORY, 0);
    if (saved < 0) return -1;
    int result = -1;
    if (!single(51, (long)".")) {
        if (!single(49, (long)"/")) result = runtime_session(child, channels);
        if (single(50, saved) || single(51, (long)".") || single(49, (long)"/")) result = -1;
    }
    if (close_linux(saved)) result = -1;
    return result;
#else
    return prepare() ? -1 : serve_processes(child, channels);
#endif
}
