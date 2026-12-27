#include "port.h"
#include "../core/volume.h"
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#if !defined(LINXNU_ROOT) || defined(LINXNU_BLOCK_WRITES)
#error Claims require the read-only root layout
#endif

enum { START = 2 << 20, LENGTH = 128 << 20, TOTAL = 131 << 20, SECTOR = 512 };

static int descriptor(const char *s) {
    if (!s || !*s || *s == '0' || strspn(s, "0123456789") != strlen(s)) return -1;
    errno = 0;
    long fd = strtol(s, NULL, 10);
    return errno || fd < 3 || fd > INT_MAX ? -1 : (int)fd;
}

static int record(struct volume_selection *target) {
    _Static_assert(sizeof *target == 48, "Unexpected selection record");
    struct stat st;
    unsigned char extra;
    int flags = fcntl(STDIN_FILENO, F_GETFL);
    return flags >= 0 && (flags & (O_ACCMODE | O_NONBLOCK)) == (O_RDONLY | O_NONBLOCK) &&
           !fstat(STDIN_FILENO, &st) && S_ISFIFO(st.st_mode) &&
           read(STDIN_FILENO, target, sizeof *target) == (ssize_t)sizeof *target &&
           !read(STDIN_FILENO, &extra, 1) && target->parent == TOTAL && target->sector == SECTOR &&
           target->start == START && target->length == LENGTH && target->kind == PARTITION_DATA;
}

static int read_image(void *opaque, volume_word pos, void *dst, volume_word n) {
    int fd = *(int *)opaque;
    if (!n || n > 16384 || pos > TOTAL || n > TOTAL - pos) return -1;
    return pread(fd, dst, n, (off_t)pos) == (ssize_t)n ? 0 : -1;
}

static int stamped(int fd, off_t position, const struct volume_selection *target) {
    unsigned char expected[SECTOR] = "LINXNU-DA-TEST", actual[SECTOR];
    memcpy(expected + 16, target->id, sizeof target->id);
    return pread(fd, actual, sizeof actual, position) == (ssize_t)sizeof actual &&
           !memcmp(expected, actual, sizeof expected);
}

static int fixture(int image, const struct volume_selection *target) {
    struct stat st;
    struct volume_range range;
    struct volume_source disk = {.read = read_image, .context = &image, .length = TOTAL};
    int flags = fcntl(image, F_GETFL);
    return flags >= 0 && (flags & O_ACCMODE) == O_RDONLY && !fstat(image, &st) &&
           S_ISREG(st.st_mode) && st.st_size == TOTAL && st.st_uid == geteuid() &&
           (st.st_mode & 07777) == 0400 && st.st_nlink == 1 && !flock(image, LOCK_EX | LOCK_NB) &&
           linux_partition(&disk, SECTOR, target->id, &range) && range.kind == PARTITION_DATA &&
           range.start == START && range.length == LENGTH && stamped(image, START, target);
}

#ifdef LINXNU_ATTACHED_TEST
#ifndef __APPLE__
#error The live claims test requires macOS
#endif
#include <CoreFoundation/CoreFoundation.h>
#include <DiskArbitration/DiskArbitration.h>
#include <IOKit/IOKitLib.h>
#include <stdint.h>

struct party {
    DASessionRef session;
    DADiskRef disk;
    DADissenterRef busy;
    uint64_t serial;
    int releases, pending, held, invalid;
    DAReturn status;
};

static int same_disk(const struct party *party, DADiskRef disk) {
    if (!disk || !party->disk || !CFEqual(disk, party->disk)) return 0;
    io_service_t media = DADiskCopyIOMedia(disk);
    if (!media) return 0;
    uint64_t serial = 0;
    int ok = !IORegistryEntryGetRegistryEntryID(media, &serial) && serial == party->serial;
    IOObjectRelease(media);
    return ok;
}

enum { NO_DESCRIPTION = 76, ALREADY_CLAIMED = 77 };

static int refusal(const struct party *party) {
    if (party->invalid || !same_disk(party, party->disk)) return 75;
    CFDictionaryRef desc = DADiskCopyDescription(party->disk);
    if (!desc) return NO_DESCRIPTION;
    CFBooleanRef whole = CFDictionaryGetValue(desc, kDADiskDescriptionMediaWholeKey);
    CFBooleanRef leaf = CFDictionaryGetValue(desc, kDADiskDescriptionMediaLeafKey);
    CFBooleanRef writable = CFDictionaryGetValue(desc, kDADiskDescriptionMediaWritableKey);
    int status = 0;
    if (CFDictionaryGetValue(desc, kDADiskDescriptionVolumePathKey)) status = 78;
    else if (!whole || !leaf || !writable) status = 79;
    else if (CFGetTypeID(whole) != CFBooleanGetTypeID() || CFGetTypeID(leaf) != CFBooleanGetTypeID() ||
             CFGetTypeID(writable) != CFBooleanGetTypeID()) status = 80;
    else if (whole != kCFBooleanFalse) status = 81;
    else if (leaf != kCFBooleanTrue) status = 82;
    else if (writable != kCFBooleanFalse) status = 83;
    else if (DADiskIsClaimed(party->disk)) status = ALREADY_CLAIMED;
    CFRelease(desc);
    return status;
}

static int begin(struct party *party, io_service_t media, uint64_t serial) {
    party->serial = serial;
    party->session = DASessionCreate(NULL);
    if (!party->session) return 72;
    DASessionScheduleWithRunLoop(party->session, CFRunLoopGetCurrent(), kCFRunLoopDefaultMode);
    party->disk = DADiskCreateFromIOMedia(NULL, party->session, media);
    if (!party->disk) return 73;
    party->busy = DADissenterCreate(NULL, (DAReturn)kDAReturnBusy, NULL);
    return party->busy ? 0 : 74;
}

static int relinquish(struct party *party) {
    if (!party->held || !same_disk(party, party->disk)) return 0;
    DADiskUnclaim(party->disk);
    party->held = 0;
    return 1;
}

static void finish(struct party *party) {
    relinquish(party);
    if (party->session)
        DASessionUnscheduleFromRunLoop(party->session, CFRunLoopGetCurrent(), kCFRunLoopDefaultMode);
    if (party->busy) CFRelease(party->busy);
    if (party->disk) CFRelease(party->disk);
    if (party->session) CFRelease(party->session);
}

static DADissenterRef deny_release(DADiskRef disk, void *context) {
    struct party *party = context;
    if (!party->held || !same_disk(party, disk)) {
        party->invalid = 1;
        return NULL;
    }
    party->releases++;
    return (DADissenterRef)CFRetain(party->busy);
}

static void claimed(DADiskRef disk, DADissenterRef error, void *context) {
    struct party *party = context;
    if (!party->pending || !same_disk(party, disk)) party->invalid = 1;
    party->status = error ? DADissenterGetStatus(error) : kDAReturnSuccess;
    party->held = !error;
    party->pending = 0;
}

static int request(struct party *party, DAReturn expected, int prior) {
    if (party->invalid || party->pending || party->held || !same_disk(party, party->disk)) return 0;
    if (refusal(party) != prior) return 0;
    party->pending = 1;
    CFTimeInterval budget = prior == ALREADY_CLAIMED && expected == kDAReturnSuccess ? 18.0 : 4.0;
    CFAbsoluteTime until = CFAbsoluteTimeGetCurrent() + budget;
    DADiskClaim(party->disk, kDADiskClaimOptionDefault, deny_release, party, claimed, party);
    while (party->pending && !party->invalid) {
        CFTimeInterval left = until - CFAbsoluteTimeGetCurrent();
        if (left <= 0) return 0;
        SInt32 reason = CFRunLoopRunInMode(kCFRunLoopDefaultMode, left, 1);
        if (party->pending && reason != kCFRunLoopRunHandledSource) return 0;
    }
    return !party->invalid && party->status == expected && party->held == (expected == kDAReturnSuccess);
}

static int verify(int fd, const struct volume_selection *target, uint64_t serial) {
    return serial && linxnu_attachment(fd, target) == serial && stamped(fd, 0, target);
}

static int rehearse(int fd, const struct volume_selection *target, int negotiate) {
    uint64_t serial = linxnu_attachment(fd, target);
    if (!serial || !stamped(fd, 0, target)) return 66;
    CFMutableDictionaryRef match = IORegistryEntryIDMatching(serial);
    if (!match) return 66;
    io_service_t media = IOServiceGetMatchingService(kIOMainPortDefault, match);
    if (!media) return 66;
    struct party a = {0}, b = {0};
    int status = begin(&a, media, serial);
    if (!status) status = begin(&b, media, serial);
    if (status) goto done;
    status = 67;
    if (CFEqual(a.session, b.session)) goto done;
    int prior = negotiate ? ALREADY_CLAIMED : 0;
    for (int attempt = 0; ; ++attempt) {
        int first = refusal(&a), second = refusal(&b);
        if (first == prior && second == prior) break;
        status = first != prior ? first : second;
        if (!status) status = 84;
        if ((status != NO_DESCRIPTION && status != ALREADY_CLAIMED) || attempt == 50) goto done;
        usleep(50000);
    }
    status = 68;
    if (!verify(fd, target, serial)) goto done;
    if (!request(&a, kDAReturnSuccess, prior)) {
        if (a.status == (DAReturn)kDAReturnBusy) status = 85;
        if (a.status == (DAReturn)kDAReturnNotPermitted) status = 86;
        if (a.status == (DAReturn)kDAReturnNotPrivileged) status = 87;
        if (a.pending) status = 88;
        goto done;
    }
    if (!DADiskIsClaimed(a.disk) || !DADiskIsClaimed(b.disk) || a.releases) goto done;
    status = 69;
    if (!verify(fd, target, serial) || !request(&b, (DAReturn)kDAReturnBusy, ALREADY_CLAIMED) ||
        a.invalid || a.releases != 1 || b.releases || !DADiskIsClaimed(a.disk)) goto done;
    status = 70;
    if (!relinquish(&a) || !verify(fd, target, serial) || refusal(&a) || refusal(&b) ||
        !request(&b, kDAReturnSuccess, 0) || !DADiskIsClaimed(b.disk) ||
        a.invalid || a.releases != 1 || b.releases) goto done;
    status = 71;
    if (!relinquish(&b) || refusal(&a) || refusal(&b) || !verify(fd, target, serial)) goto done;
    status = 0;
done:
    finish(&b);
    finish(&a);
    IOObjectRelease(media);
    return status;
}
#endif

int main(int argc, char **argv) {
#ifdef LINXNU_ATTACHED_TEST
    if ((argc != 3 && !(argc == 4 && !strcmp(argv[3], "--request-fixture-release"))) || !geteuid()) return 64;
#elif defined(LINXNU_MEDIA_FIXTURE)
    if (argc != 3 || !geteuid()) return 64;
#else
    if (argc != 2) return 64;
#endif
    int image = descriptor(argv[1]);
    struct volume_selection target;
    if (image < 0 || !record(&target) || !fixture(image, &target)) return 65;
#ifdef LINXNU_ATTACHED_TEST
    int fd = descriptor(argv[2]);
    if (fd < 0 || fd == image) return 64;
    int status = rehearse(fd, &target, argc == 4);
    if (status) return status;
    if (close(fd) || !fixture(image, &target)) return 71;
#elif defined(LINXNU_MEDIA_FIXTURE)
    int fd = descriptor(argv[2]);
    if (fd < 0 || fd == image) return 64;
    unsigned long identity = linxnu_media_identity(fd, &target, 1);
    if (!identity) return 89;
    int ok = linxnu_lease_enter();
    if (ok) {
        ok = stamped(fd, 0, &target);
        linxnu_lease_leave();
    }
    ok = ok && linxnu_media_identity(fd, &target, 0) == identity && linxnu_lease_live();
    if (!linxnu_lease_end() || linxnu_lease_live()) return 91;
    if (!ok || close(fd) || !fixture(image, &target)) return 90;
#endif
    return close(image) ? 71 : 0;
}
