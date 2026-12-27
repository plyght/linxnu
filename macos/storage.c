#include "port.h"
#include "../core/volume.h"
#include "../lab/btrfs.h"
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#ifdef LINXNU_MEDIA_WRITE
#include <sys/disk.h>
#include <sys/ioctl.h>
#endif

typedef unsigned long word;

#if defined(LINXNU_ATTACHED_TEST) && (!defined(__APPLE__) || !defined(LINXNU_ROOT) || defined(LINXNU_BLOCK_WRITES))
#error Incompatible attached image test mode
#endif
#if defined(LINXNU_DIRECT_TEST) && (!defined(LINXNU_ATTACHED_TEST) || !defined(LINXNU_NIRI_ROOT))
#error Direct reads require the attached image root service
#endif
#if defined(LINXNU_MEDIA_WRITE) && (!defined(__APPLE__) || !defined(LINXNU_MEDIA_READER) || \
    !defined(LINXNU_PERSISTENCE) || !defined(LINXNU_SESSION_CONFIG) || !defined(LINXNU_NIRI_ROOT))
#error Writable media requires the macOS desktop filesystem service
#endif
#if defined(LINXNU_MEDIA_READER) && (!defined(LINXNU_ROOT) || defined(LINXNU_ATTACHED_TEST) || \
    defined(LINXNU_BLOCK_WRITES) != defined(LINXNU_MEDIA_WRITE))
#error Invalid partition access mode
#endif

extern long linxnu_volume(void *, word, void (*)(const char *, int), unsigned long long (*)(void),
                          const struct volume_source *, enum volume_format, exercise_fn)
                          __asm__("_linxnu_volume");

struct file {
    int fd;
    word offset;
    word size;
    word count;
    word transferred;
#ifdef LINXNU_MEDIA_READER
    struct volume_selection target;
    word identity;
    int failed;
#endif
#ifdef LINXNU_ATTACHED_TEST
    struct volume_selection target;
    int slice, failed;
    word serial, verified;
#ifdef LINXNU_DIRECT_TEST
    word parent_serial;
#endif
#endif
#ifdef LINXNU_BLOCK_WRITES
    const struct stat *original;
    word writes;
    word synced;
#endif
};

#ifdef LINXNU_BLOCK_WRITES
#ifdef LINXNU_MEDIA_WRITE
static int writable_child(struct file *file) {
    struct stat info;
    int flags = fcntl(file->fd, F_GETFL);
    return file->identity && !file->failed && !file->offset && file->size == file->target.length &&
           flags >= 0 && (flags & (O_ACCMODE | O_SYNC | O_APPEND | O_EVTONLY)) == (O_RDWR | O_SYNC) &&
           !fstat(file->fd, &info) && S_ISBLK(info.st_mode) &&
           info.st_rdev == file->original->st_rdev && info.st_ino == file->original->st_ino &&
           info.st_dev == file->original->st_dev && linxnu_lease_live();
}

static int current_child(struct file *file) {
    return writable_child(file) && linxnu_media_identity(file->fd, &file->target, 0) == file->identity &&
           linxnu_lease_live();
}
#else
static int disposable(const struct file *file, int mode) {
    struct stat info;
    int flags = fcntl(file->fd, F_GETFL);
    return flags >= 0 && (flags & (O_ACCMODE | O_APPEND)) == mode &&
           !fstat(file->fd, &info) && S_ISREG(info.st_mode) && !info.st_nlink &&
           info.st_uid == geteuid() && (info.st_mode & 07777) == 0600 &&
           info.st_dev == file->original->st_dev && info.st_ino == file->original->st_ino &&
           !file->offset && info.st_size == (off_t)file->size &&
           lseek(file->fd, 0, SEEK_CUR) >= 0;
}
#endif

static int write_at(void *context, word pos, const void *src, word n) {
    struct file *file = context;
#ifdef LINXNU_PERSISTENCE
    const word limit = 16384;
#else
    const word limit = 4096;
#endif
    if (!n || n > limit || pos > file->size || n > file->size - pos) return -1;
#ifdef LINXNU_MEDIA_WRITE
    if (!file->target.sector || (pos | n) % file->target.sector ||
        !(file->writes ? writable_child(file) : current_child(file)) || !linxnu_lease_enter()) {
        file->failed = 1;
        return -1;
    }
#else
    if (!disposable(file, O_RDWR)) return -1;
#endif
    ssize_t rc;
    do {
        rc = pwrite(file->fd, src, n, (off_t)pos);
    } while (rc < 0 && errno == EINTR);
#ifdef LINXNU_MEDIA_WRITE
    linxnu_lease_leave();
    if (rc < 0 || (word)rc != n || !linxnu_lease_live()) {
        file->failed = 1;
        return -1;
    }
#else
    if (rc < 0 || (word)rc != n) return -1;
#endif
    file->writes++;
    return 0;
}

static int sync_file(void *context) {
    struct file *file = context;
#ifdef LINXNU_MEDIA_WRITE
    if (!current_child(file) || !linxnu_lease_enter()) {
        file->failed = 1;
        return -1;
    }
#else
    if (!disposable(file, O_RDWR)) return -1;
#endif
    int rc;
    do {
        rc = fsync(file->fd);
    } while (rc && errno == EINTR);
#ifdef LINXNU_MEDIA_WRITE
    if (!rc && linxnu_lease_live()) {
        do {
            rc = ioctl(file->fd, DKIOCSYNCHRONIZECACHE, 0);
        } while (rc && errno == EINTR);
    } else rc = -1;
    linxnu_lease_leave();
    if (rc || !current_child(file)) {
        file->failed = 1;
        return -1;
    }
#else
    if (rc) return -1;
#endif
    file->synced++;
    return 0;
}
#endif

static int read_exact(int fd, word pos, void *dst, word n) {
    ssize_t rc;
    do {
        rc = pread(fd, dst, n, (off_t)pos);
    } while (rc < 0 && errno == EINTR);
    return rc < 0 || (word)rc != n ? -1 : 0;
}

#ifdef LINXNU_DIRECT_TEST
static int read_gpt(void *context, word pos, void *dst, word n) {
    struct file *file = context;
    const word end = file->target.parent - 512;
    if (!((n == 512 && (pos == 0 || pos == 512 || pos == end)) ||
          (n == 16384 && (pos == 1024 || pos == end - 16384)))) return -1;
    if (read_exact(file->fd, pos, dst, n)) return -1;
    if (!pos && (memcmp(dst, "LINXNU-DIRECT-V1", 16) ||
                 memcmp((unsigned char *)dst + 16, file->target.id, 16))) return -1;
    return 0;
}

static int direct_match(struct file *file) {
    const struct volume_selection *target = &file->target;
    if ((target->id[7] >> 4) != 4 || (target->id[8] & 0xc0) != 0x80 ||
        target->sector != 512 || target->kind != PARTITION_DATA || target->start != (2ul << 20) ||
        (target->length != (256ul << 20) && target->length != (512ul << 20)) ||
        target->parent != target->length + (3ul << 20)) return 0;
    word serial = linxnu_pair(file->fd, file->slice, target, &file->parent_serial);
    if (!serial || (file->serial && file->serial != serial)) return 0;
    struct volume_source disk = {.read = read_gpt, .context = file, .length = target->parent};
    struct volume_range range;
    if (!linux_partition(&disk, target->sector, target->id, &range) ||
        range.kind != target->kind || range.start != target->start || range.length != target->length ||
        serial != linxnu_pair(file->fd, file->slice, target, &file->parent_serial)) return 0;
    file->serial = serial;
    file->size = range.length;
    return 1;
}
#elif defined(LINXNU_ATTACHED_TEST)
static int slice_read(struct file *file, word pos, unsigned char *dst, word n) {
    unsigned char expected[4096];
    if (file->failed || read_exact(file->slice, pos, dst, n)) return -1;
    for (word i = 0; i < n; i += sizeof expected) {
        word bytes = n - i > sizeof expected ? sizeof expected : n - i;
        if (read_exact(file->fd, file->offset + pos + i, expected, bytes) ||
            memcmp(dst + i, expected, bytes)) return -1;
    }
    file->verified++;
    return 0;
}
#endif

static int read_at(void *context, word pos, void *dst, word n) {
    struct file *file = context;
    if (!n || pos > file->size || n > file->size - pos || n > 16384) return -1;
#ifdef LINXNU_MEDIA_READER
    int ok = file->identity && !file->failed && linxnu_lease_enter();
    if (ok) {
        ok = !read_exact(file->fd, pos, dst, n);
        linxnu_lease_leave();
    }
    if (!ok || !linxnu_lease_live()) {
        memset(dst, 0, n);
        file->failed = 1;
        return -1;
    }
#elif defined(LINXNU_DIRECT_TEST)
    if (!file->serial || !file->parent_serial || file->failed ||
        !linxnu_pair_live(file->fd, file->slice, &file->target) ||
        read_exact(file->slice, pos, dst, n) || !linxnu_pair_live(file->fd, file->slice, &file->target)) {
        memset(dst, 0, n);
        file->failed = 1;
        return -1;
    }
    file->verified++;
#else
#ifdef LINXNU_ATTACHED_TEST
    if (file->serial) {
        if (slice_read(file, pos, dst, n)) {
            file->failed = 1;
            return -1;
        }
    } else
#endif
    if (read_exact(file->fd, file->offset + pos, dst, n)) return -1;
#endif
    file->count++;
    file->transferred += n;
    return 0;
}

static enum volume_format detect(struct file *file) {
    unsigned char primary[BTRFS_SUPER_SIZE];
    if (read_at(file, 0, primary, sizeof primary)) return VOLUME_UNKNOWN;
    if (!memcmp(primary, "LUKS\xba\xbe", 6)) {
#ifdef LINXNU_MEDIA_READER
        fputs("Partition rejected at LUKS signature\n", stderr);
#endif
        return VOLUME_UNKNOWN;
    }
#ifdef LINXNU_ROOT
    static const unsigned char boot[1024];
    if (!root_size_valid(file->size) || memcmp(primary, boot, sizeof boot)) return VOLUME_UNKNOWN;
#endif
    int ext4 = ext4_clean(primary + 1024, file->size);
#ifdef LINXNU_MEDIA_WRITE
    if (ext4 && (1024ul << primary[1024 + 0x18]) < file->target.sector) return VOLUME_UNKNOWN;
#endif
#ifdef LINXNU_DURABILITY
    static const unsigned char uuid[] = {
        0x11,0x11,0x11,0x11,0x22,0x22,0x43,0x33,0x84,0x44,0x55,0x55,0x55,0x55,0x55,0x55
    };
    static const unsigned char zero[1024];
    if (memcmp(primary, zero, sizeof zero) ||
        (ext4 && (file->size != 16ul << 20 || memcmp(primary + 1024 + 0x68, uuid, sizeof uuid))))
        return VOLUME_UNKNOWN;
#endif
    if (read_at(file, BTRFS_PRIMARY, primary, sizeof primary)) return VOLUME_UNKNOWN;
    if (memcmp(primary + 64, "_BHRfS_M", 8)) return ext4 ? VOLUME_EXT4 : VOLUME_UNKNOWN;
#ifdef LINXNU_ROOT
    struct volume_source source = {.read = read_at, .context = file, .length = file->size};
    if (ext4 || !btrfs_root(primary, &source)) return VOLUME_UNKNOWN;
#else
    unsigned char mirror[BTRFS_SUPER_SIZE];
    if (ext4 || read_at(file, BTRFS_MIRROR, mirror, sizeof mirror) ||
        !btrfs_sample(primary, mirror, file->size)) return VOLUME_UNKNOWN;
#endif
    return VOLUME_BTRFS;
}

#ifdef LINXNU_ROOT
static int read_selection(const char *number, struct volume_selection *record) {
    _Static_assert(sizeof *record == 48, "Unexpected partition selection layout");
    if (!*number || *number == '0' || strspn(number, "0123456789") != strlen(number)) return 0;
    errno = 0;
    long fd = strtol(number, NULL, 10);
    if (errno || fd < 3 || fd > INT_MAX) return 0;
    struct stat st;
    int flags = fcntl((int)fd, F_GETFL);
    if (flags < 0 || (flags & (O_ACCMODE | O_NONBLOCK)) != (O_RDONLY | O_NONBLOCK) ||
        fstat((int)fd, &st) || !S_ISFIFO(st.st_mode)) return 0;
    unsigned char raw[sizeof *record + 1];
    size_t used = 0;
    while (used < sizeof raw) {
        ssize_t n = read((int)fd, raw + used, sizeof raw - used);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) { used = 0; break; }
        if (!n) break;
        used += (size_t)n;
    }
    if (close((int)fd) || used != sizeof *record) return 0;
    memcpy(record, raw, sizeof *record);
    return root_size_valid(record->length) &&
           (record->kind == PARTITION_DATA || record->kind == PARTITION_ARM64_ROOT);
}
#endif

static int select_volume(struct file *file) {
#ifdef LINXNU_MEDIA_READER
    const char *number = getenv("LINXNU_MEDIA_SELECTION");
    struct volume_selection *s = &file->target;
    static const unsigned char empty[16];
    if (!number || !read_selection(number, s) || !memcmp(empty, s->id, sizeof empty) ||
        (s->sector != 512 && s->sector != 4096) || s->parent % s->sector || s->start % s->sector ||
        s->start < 2 * s->sector + 16384 || s->start >= s->parent ||
        s->length > s->parent - s->start || s->parent - s->start - s->length < s->sector + 16384) return 0;
    file->size = s->length;
    file->identity = linxnu_media_identity(file->fd, s, 1);
    return file->identity && linxnu_media_identity(file->fd, s, 0) == file->identity;
#else
    const char *table = getenv("LINXNU_SAMPLE_GPT");
#ifdef LINXNU_ATTACHED_TEST
#ifdef LINXNU_DIRECT_TEST
    static const char prefix[] = "direct-v1:";
#else
    static const char prefix[] = "attached-v1:";
#endif
    if (!table || strncmp(table, prefix, sizeof prefix - 1)) return 0;
    const char *number = table + sizeof prefix - 1;
    size_t digits = strspn(number, "0123456789");
    if (!digits || *number == '0' || number[digits] != ':') return 0;
    errno = 0;
    long fd = strtol(number, NULL, 10);
    if (errno || fd < 3 || fd > INT_MAX || fd == file->fd ||
        !read_selection(number + digits + 1, &file->target)) return 0;
    file->slice = (int)fd;
#ifdef LINXNU_DIRECT_TEST
    return direct_match(file);
#else
    if (file->target.parent != file->size) return 0;
    unsigned int sector = file->target.sector;
    const unsigned char *id = file->target.id;
#endif
#else
    if (!table) return 1;
    unsigned int sector = !strcmp(table, "4096") ? 4096 : !strcmp(table, "512") ? 512 : 0;
    const unsigned char fixture_id[] = {
        0x81,0x34,0x5d,0x6c,0xab,0x21,0xcf,0x48,0x8f,0x03,0x00,0x45,0x9b,0x6a,0x63,0x4b
    };
    const unsigned char *id = fixture_id;
#ifdef LINXNU_ROOT
    static const char prefix[] = "selection-v1:";
    struct volume_selection record;
    int selected = !strncmp(table, prefix, sizeof prefix - 1);
    if (selected) {
        if (!read_selection(table + sizeof prefix - 1, &record) || record.parent != file->size) return 0;
        sector = record.sector;
        id = record.id;
    }
#endif
#endif
#ifndef LINXNU_DIRECT_TEST
    struct volume_source disk = {.read = read_at, .context = file, .length = file->size};
    struct volume_range area;
    if (!linux_partition(&disk, sector, id, &area)) return 0;
#ifdef LINXNU_ROOT
    if (area.start > file->size || area.length > file->size - area.start) return 0;
#ifdef LINXNU_ATTACHED_TEST
    if (area.start != file->target.start || area.length != file->target.length ||
        area.kind != file->target.kind) return 0;
    file->serial = linxnu_attachment(file->slice, &file->target);
    if (!file->serial) return 0;
#else
    if (selected && (area.start != record.start || area.length != record.length ||
                     area.kind != record.kind)) return 0;
#endif
#endif
    file->offset = area.start;
    file->size = area.length;
    return 1;
#endif
#endif
}

static int same_file(const struct stat *before, int fd) {
    struct stat after;
    if (fstat(fd, &after) || before->st_dev != after.st_dev ||
        before->st_ino != after.st_ino || before->st_size != after.st_size) return 0;
#ifdef __APPLE__
    return before->st_mtimespec.tv_sec == after.st_mtimespec.tv_sec &&
           before->st_mtimespec.tv_nsec == after.st_mtimespec.tv_nsec;
#else
    return before->st_mtim.tv_sec == after.st_mtim.tv_sec &&
           before->st_mtim.tv_nsec == after.st_mtim.tv_nsec;
#endif
}

#ifdef LINXNU_MEDIA_PROBE
#if !defined(LINXNU_MEDIA_READER) || defined(LINXNU_BLOCK_WRITES)
#error The partition probe requires the read-only macOS verifier
#endif
int main(void) {
    if (!getuid() || geteuid() != getuid() || getegid() != getgid()) return 64;
#else
long linxnu_run(void *arena, word bytes, void (*output)(const char *, int),
                unsigned long long (*now)(void), exercise_fn exercise) {
#endif
#ifdef LINXNU_MEDIA_READER
    if (getenv("LINXNU_SAMPLE_FD") || getenv("LINXNU_SAMPLE_GPT") || getenv("LINXNU_DURABILITY")) return -1;
    const char *source = getenv("LINXNU_MEDIA_FD");
#else
    const char *source = getenv("LINXNU_SAMPLE_FD");
#endif
    if (!source || !*source || strspn(source, "0123456789") != strlen(source)) return -1;
    errno = 0;
    long fd = strtol(source, NULL, 10);
    if (errno || fd < 3 || fd > INT_MAX) return -1;
#ifdef LINXNU_MEDIA_WRITE
    const char *access = getenv("LINXNU_MEDIA_ACCESS");
    if (!access || strcmp(access, "read-write")) return -1;
    int mode = O_RDWR;
#else
    if (getenv("LINXNU_MEDIA_ACCESS")) return -1;
    int mode = O_RDONLY;
#endif
#if defined(LINXNU_BLOCK_WRITES) && !defined(LINXNU_MEDIA_WRITE)
    const char *action = getenv("LINXNU_DURABILITY");
    if (!action || getenv("LINXNU_SAMPLE_GPT")) return -1;
    if (!strcmp(action, "write")) mode = O_RDWR;
    else if (strcmp(action, "verify")) return -1;
#endif
    struct stat info;
#if defined(LINXNU_DIRECT_TEST) || defined(LINXNU_MEDIA_READER)
    if (getenv("LINXNU_DURABILITY") || fstat((int)fd, &info) || !S_ISBLK(info.st_mode)) return -1;
    int flags = fcntl((int)fd, F_GETFL);
    if (flags < 0 || (flags & (O_ACCMODE | O_APPEND)) != mode) return -1;
    struct file file = {.fd = (int)fd};
#ifdef LINXNU_MEDIA_WRITE
    if (fcntl(file.fd, F_SETFD, FD_CLOEXEC)) return -1;
    file.original = &info;
#endif
#else
    if (fstat((int)fd, &info) || !S_ISREG(info.st_mode) || info.st_size < (1 << 20) ||
        (fcntl((int)fd, F_GETFL) & O_ACCMODE) != mode) return -1;
    struct file file = {.fd = (int)fd, .size = (word)info.st_size};
#ifdef LINXNU_BLOCK_WRITES
    file.original = &info;
    if (!disposable(&file, mode)) return -1;
#ifdef LINXNU_PERSISTENCE
#ifdef LINXNU_SESSION_CONFIG
    if (mode != O_RDWR || !root_size_valid(file.size)) return -1;
#else
    if (mode != O_RDWR || (file.size != (256ul << 20) && file.size != (512ul << 20))) return -1;
#endif
#endif
#endif
    if (flock(file.fd, LOCK_EX | LOCK_NB)) return -1;
#endif
    enum volume_format format = select_volume(&file) ? detect(&file) : VOLUME_UNKNOWN;
#ifdef LINXNU_MEDIA_PROBE
    int valid = file.identity && !file.failed && file.count && file.count <= 4 && same_file(&info, file.fd) &&
                linxnu_lease_live() && linxnu_media_identity(file.fd, &file.target, 0) == file.identity;
    if (close(file.fd)) valid = 0;
    if (file.identity && !linxnu_lease_end()) valid = 0;
    if (!valid) return 125;
    fputs("PASS selected child read-only, claim released\n", stderr);
    if (format == VOLUME_UNKNOWN) return 65;
    return puts(format == VOLUME_EXT4 ? "ext4" : "btrfs") < 0;
#else
#ifdef LINXNU_MEDIA_WRITE
    if (format != VOLUME_UNKNOWN && sync_file(&file)) {
        fputs("Partition flush unavailable before mount\n", stderr);
        format = VOLUME_UNKNOWN;
    }
#endif
#ifdef LINXNU_DIRECT_TEST
    word initial = file.verified;
#endif
    long result = -1;
    if (format != VOLUME_UNKNOWN && same_file(&info, file.fd)) {
        struct volume_source volume = {.read = read_at, .context = &file, .length = file.size};
#ifdef LINXNU_BLOCK_WRITES
        if (mode == O_RDWR) {
            volume.write = write_at;
            volume.sync = sync_file;
#if defined(LINXNU_PERSISTENCE) && defined(LINXNU_SESSION_CONFIG)
            volume.preflight = 1;
#endif
        }
#endif
        result = linxnu_volume(arena, bytes, output, now, &volume, format, exercise);
    }
#ifdef LINXNU_MEDIA_WRITE
    if (result > 0 && (file.synced < 2 || sync_file(&file))) result = -1;
#elif defined(LINXNU_BLOCK_WRITES)
    if (!disposable(&file, mode) || (mode == O_RDWR && (!file.writes || file.synced < 2)))
        result = -1;
#endif
    if (mode == O_RDONLY && !same_file(&info, file.fd)) result = -1;
#ifdef LINXNU_MEDIA_READER
    if (file.identity) {
        if (file.failed || !file.count || !linxnu_lease_live() ||
            linxnu_media_identity(file.fd, &file.target, 0) != file.identity) result = -1;
#ifdef LINXNU_MEDIA_WRITE
        if (close(file.fd)) result = -1;
        file.fd = -1;
#endif
        if (!linxnu_lease_end()) result = -1;
    } else result = -1;
#endif
#ifdef LINXNU_ATTACHED_TEST
#ifdef LINXNU_DIRECT_TEST
    if (file.failed || file.verified <= initial || !file.serial || !direct_match(&file)) result = -1;
#else
    if (file.failed || !file.verified || !file.serial ||
        file.serial != linxnu_attachment(file.slice, &file.target)) result = -1;
#endif
    if (file.slice && close(file.slice)) result = -1;
#endif
#ifndef LINXNU_ROOT
    if (flock(file.fd, LOCK_UN)) result = -1;
#endif
    if (file.fd >= 0 && close(file.fd)) result = -1;
    if (result > 0) {
#ifdef LINXNU_MEDIA_WRITE
        fputs("PASS selected child read-write, flushed, closed and claim released\n", stderr);
#elif defined(LINXNU_MEDIA_READER)
        fputs("PASS selected child read-only, claim released\n", stderr);
#elif defined(LINXNU_DIRECT_TEST)
        fprintf(stderr, "PASS read-only device, %lu direct partition reads\n", file.verified - initial);
#elif defined(LINXNU_ATTACHED_TEST)
        fprintf(stderr, "PASS read-only attached image, %lu verified partition reads\n", file.verified);
#endif
#ifdef LINXNU_MEDIA_WRITE
        fprintf(stderr, "PASS %s unmounted, %lu writes, %lu syncs\n",
                format == VOLUME_EXT4 ? "ext4" : "btrfs", file.writes, file.synced);
#elif defined(LINXNU_BLOCK_WRITES)
        fprintf(stderr, "PASS %s %s, %lu writes, %lu syncs\n",
                format == VOLUME_EXT4 ? "ext4" : "btrfs", action, file.writes, file.synced);
#else
        fprintf(stderr, "PASS %s unmounted, %lu reads, %lu bytes requested, %lu bytes available\n",
                format == VOLUME_EXT4 ? "ext4" : "btrfs", file.count, file.transferred, file.size);
#endif
    } else {
        fputs("Volume rejected or session failed\n", stderr);
    }
    return result;
#endif
}
