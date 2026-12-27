#include "port.h"
#include "../core/volume.h"
#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/disk.h>
#include <sys/ioctl.h>
#include <unistd.h>

#if !defined(LINXNU_MEDIA_FIXTURE) || !defined(LINXNU_MEDIA_WRITE)
#error This check requires a marked writable test attachment
#endif

int main(int argc, char **argv) {
    if (argc != 2 || !geteuid() || getuid() != geteuid()) return 64;
    char *last;
    errno = 0;
    long number = strtol(argv[1], &last, 10);
    if (errno || *last || number < 3 || number > INT_MAX) return 64;
    int fd = (int)number;
    struct volume_selection target;
    if (fread(&target, sizeof target, 1, stdin) != 1 || fgetc(stdin) != EOF || ferror(stdin) ||
        target.length != 256ul << 20) return 65;
    unsigned long identity = linxnu_media_identity(fd, &target, 1);
    if (!identity) return 66;
    unsigned char expected[4096] = "LINXNU-DA-TEST", actual[4096];
    memcpy(expected + 16, target.id, sizeof target.id);
    int stage = 0;
    if (!linxnu_lease_enter()) stage = 67;
    else {
        if (pread(fd, actual, sizeof actual, 0) != (ssize_t)sizeof actual ||
            memcmp(actual, expected, sizeof actual)) stage = 67;
        else if (fsync(fd)) stage = 68;
        else if (!linxnu_lease_live() || ioctl(fd, DKIOCSYNCHRONIZECACHE, 0)) stage = 69;
        linxnu_lease_leave();
    }
    if (!stage && (linxnu_media_identity(fd, &target, 0) != identity || !linxnu_lease_live())) stage = 70;
    if (close(fd) && !stage) stage = 71;
    if (!linxnu_lease_end() && !stage) stage = 72;
    return stage;
}
