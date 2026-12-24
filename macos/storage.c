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

typedef unsigned long word;

extern long linxnu_volume(void *, word, void (*)(const char *, int), unsigned long long (*)(void),
                          const struct volume_source *, enum volume_format, exercise_fn)
                          __asm__("_linxnu_volume");

struct file {
    int fd;
    word offset;
    word size;
    word count;
    word transferred;
};

static int read_at(void *context, word pos, void *dst, word n) {
    struct file *file = context;
    if (!n || pos > file->size || n > file->size - pos || n > 16384) return -1;
    ssize_t rc;
    do {
        rc = pread(file->fd, dst, n, (off_t)(file->offset + pos));
    } while (rc < 0 && errno == EINTR);
    if (rc < 0 || (word)rc != n) return -1;
    file->count++;
    file->transferred += n;
    return 0;
}

static enum volume_format detect(struct file *file) {
    unsigned char primary[BTRFS_SUPER_SIZE], mirror[BTRFS_SUPER_SIZE];
    if (read_at(file, 0, primary, sizeof primary)) return VOLUME_UNKNOWN;
    if (!memcmp(primary, "LUKS\xba\xbe", 6)) return VOLUME_UNKNOWN;
    int ext4 = ext4_clean(primary + 1024, file->size);
    if (read_at(file, BTRFS_PRIMARY, primary, sizeof primary)) return VOLUME_UNKNOWN;
    if (memcmp(primary + 64, "_BHRfS_M", 8)) return ext4 ? VOLUME_EXT4 : VOLUME_UNKNOWN;
    if (ext4 || read_at(file, BTRFS_MIRROR, mirror, sizeof mirror) ||
        !btrfs_sample(primary, mirror, file->size)) return VOLUME_UNKNOWN;
    return VOLUME_BTRFS;
}

static int select_volume(struct file *file) {
    const char *table = getenv("LINXNU_SAMPLE_GPT");
    if (!table) return 1;
    unsigned int sector = !strcmp(table, "4096") ? 4096 : !strcmp(table, "512") ? 512 : 0;
    const unsigned char fixture_id[] = {
        0x81,0x34,0x5d,0x6c,0xab,0x21,0xcf,0x48,0x8f,0x03,0x00,0x45,0x9b,0x6a,0x63,0x4b
    };
    struct volume_source disk = {read_at, file, file->size};
    struct volume_range area;
    if (!linux_partition(&disk, sector, fixture_id, &area)) return 0;
    file->offset = area.start;
    file->size = area.length;
    return 1;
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

long linxnu_run(void *arena, word bytes, void (*output)(const char *, int),
                unsigned long long (*now)(void), exercise_fn exercise) {
    const char *source = getenv("LINXNU_SAMPLE_FD");
    if (!source || !*source || strspn(source, "0123456789") != strlen(source)) return -1;
    errno = 0;
    long fd = strtol(source, NULL, 10);
    if (errno || fd < 3 || fd > INT_MAX) return -1;
    struct stat info;
    if (fstat((int)fd, &info) || !S_ISREG(info.st_mode) || info.st_size < (1 << 20) ||
        (fcntl((int)fd, F_GETFL) & O_ACCMODE) != O_RDONLY ||
        flock((int)fd, LOCK_EX | LOCK_NB)) return -1;
    struct file file = {.fd = (int)fd, .size = (word)info.st_size};
    enum volume_format format = select_volume(&file) ? detect(&file) : VOLUME_UNKNOWN;
    long result = -1;
    if (format != VOLUME_UNKNOWN && same_file(&info, file.fd)) {
        struct volume_source volume = {read_at, &file, file.size};
        result = linxnu_volume(arena, bytes, output, now, &volume, format, exercise);
    }
    if (!same_file(&info, file.fd)) result = -1;
    if (flock(file.fd, LOCK_UN) || close(file.fd)) result = -1;
    if (result > 0) {
        fprintf(stderr, "PASS %s unmounted, %lu reads, %lu bytes requested, %lu bytes available\n",
                format == VOLUME_EXT4 ? "ext4" : "btrfs", file.count, file.transferred, file.size);
    } else {
        fputs("Volume rejected or session failed\n", stderr);
    }
    return result;
}
