#include "port.h"
#include "../core/volume.h"
#if !defined(__APPLE__) || !defined(LINXNU_ROOT) || \
    defined(LINXNU_BLOCK_WRITES) != defined(LINXNU_MEDIA_WRITE) || \
    defined(LINXNU_ATTACHED_TEST) == defined(LINXNU_MEDIA_READER)
#error Choose one compatible macOS partition verifier
#endif
#if defined(LINXNU_MEDIA_WRITE) && (!defined(LINXNU_MEDIA_READER) || !defined(LINXNU_PERSISTENCE))
#error Writable access requires the selected partition service
#endif
#if defined(LINXNU_AURORA_FIXTURE) && (!defined(LINXNU_MEDIA_FIXTURE) || !defined(LINXNU_MEDIA_WRITE))
#error Aurora test writes require a writable fixture build
#endif
#if defined(LINXNU_MEDIA_READER) && defined(LINXNU_DIRECT_TEST)
#error A selected media reader cannot accept the parent device
#endif
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/disk.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/param.h>
#include <sys/stat.h>
#include <unistd.h>
#include <uuid/uuid.h>

#ifdef LINXNU_MEDIA_READER
int linxnu_lease_begin(io_service_t, uint64_t, int (*)(const char *));
#ifndef LINXNU_MEDIA_FIXTURE
#define LINXNU_INTERNAL_MEDIA
#endif
#endif

static int attachment_check(int ok, const char *stage) {
    if (!ok) fprintf(stderr, "Attachment rejected at %s\n", stage);
    return ok;
}

static int number(CFDictionaryRef props, CFStringRef key, uint64_t expected) {
    CFNumberRef n = CFDictionaryGetValue(props, key);
    int64_t value;
    return n && CFGetTypeID(n) == CFNumberGetTypeID() && !CFNumberIsFloatType(n) &&
           CFNumberGetValue(n, kCFNumberSInt64Type, &value) && value >= 0 && (uint64_t)value == expected;
}

static int text(CFDictionaryRef props, CFStringRef key, const char *expected) {
    CFStringRef s = CFDictionaryGetValue(props, key);
    char value[128];
    return s && CFGetTypeID(s) == CFStringGetTypeID() &&
           CFStringGetCString(s, value, sizeof value, kCFStringEncodingASCII) &&
           CFStringGetLength(s) == (CFIndex)strlen(value) && !strcasecmp(value, expected);
}

static int transport(io_registry_entry_t disk) {
    IOOptionBits flags = kIORegistryIterateRecursively | kIORegistryIterateParents;
    CFDictionaryRef protocol = IORegistryEntrySearchCFProperty(disk, kIOServicePlane,
                                CFSTR("Protocol Characteristics"), NULL, flags);
    CFTypeRef marker = IORegistryEntrySearchCFProperty(disk, kIOServicePlane,
                        CFSTR("linxnu-image-test"), NULL, flags);
#ifdef LINXNU_INTERNAL_MEDIA
    CFStringRef link = protocol && CFGetTypeID(protocol) == CFDictionaryGetTypeID() ?
                       CFDictionaryGetValue(protocol, CFSTR("Physical Interconnect")) : NULL;
    int ok = attachment_check(link && CFGetTypeID(link) == CFStringGetTypeID() && CFStringGetLength(link) &&
                   !text(protocol, CFSTR("Physical Interconnect"), "Virtual Interface") &&
                   text(protocol, CFSTR("Physical Interconnect Location"), "Internal") && !marker, "internal media");
#else
#ifdef LINXNU_MEDIA_WRITE
    CFStringRef expected = CFSTR("readwrite");
#else
    CFStringRef expected = CFSTR("readonly");
#endif
    int ok = attachment_check(protocol && CFGetTypeID(protocol) == CFDictionaryGetTypeID() &&
                   text(protocol, CFSTR("Physical Interconnect"), "Virtual Interface"), "protocol") &&
             attachment_check(marker && CFEqual(marker, expected), "marker");
#endif
    if (marker) CFRelease(marker);
    if (protocol) CFRelease(protocol);
    return ok;
}

static int unmounted(const char *parent) {
    struct statfs *mounts = NULL;
#ifdef LINXNU_MEDIA_WRITE
    int count = getmntinfo_r_np(&mounts, MNT_NOWAIT);
#else
    int count = getmntinfo(&mounts, MNT_NOWAIT);
#endif
    size_t n = strlen(parent);
    int ok = count > 0 && mounts;
    for (int i = 0; ok && i < count; i++) {
        const char *name = mounts[i].f_mntfromname;
        if (!strncmp(name, "/dev/", 5)) name += 5;
        if (*name == 'r') name++;
        if (!strncmp(name, parent, n) && (!name[n] || name[n] == 's')) ok = 0;
    }
#ifdef LINXNU_MEDIA_WRITE
    free(mounts);
#endif
    return ok;
}

static int matches(CFDictionaryRef part, CFDictionaryRef disk, dev_t device,
                   const char *name, const char *parent, const struct volume_selection *target) {
    static const unsigned char order[] = {3, 2, 1, 0, 5, 4, 7, 6, 8, 9, 10, 11, 12, 13, 14, 15};
    uuid_t uuid;
    uuid_string_t value;
    for (unsigned int i = 0; i < sizeof uuid; i++) uuid[i] = target->id[order[i]];
    uuid_unparse(uuid, value);
    const char *kind = target->kind == PARTITION_DATA ? "0FC63DAF-8483-4772-8E79-3D69D8477DE4" :
                       target->kind == PARTITION_ARM64_ROOT ? "B921B045-1DF0-41C3-AF44-4C6F280D3FAE" : NULL;
    return kind && text(part, CFSTR("BSD Name"), name) && text(disk, CFSTR("BSD Name"), parent) &&
           number(part, CFSTR("BSD Major"), major(device)) &&
           number(part, CFSTR("BSD Minor"), minor(device)) &&
           CFDictionaryGetValue(part, CFSTR("Whole")) == kCFBooleanFalse &&
           CFDictionaryGetValue(disk, CFSTR("Whole")) == kCFBooleanTrue &&
#ifdef LINXNU_INTERNAL_MEDIA
           CFDictionaryGetValue(disk, CFSTR("Removable")) == kCFBooleanFalse &&
           CFDictionaryGetValue(disk, CFSTR("Ejectable")) == kCFBooleanFalse &&
#endif
#ifdef LINXNU_MEDIA_WRITE
           CFDictionaryGetValue(part, CFSTR("Writable")) == kCFBooleanTrue &&
           CFDictionaryGetValue(disk, CFSTR("Writable")) == kCFBooleanTrue &&
#elif !defined(LINXNU_INTERNAL_MEDIA)
           CFDictionaryGetValue(part, CFSTR("Writable")) == kCFBooleanFalse &&
           CFDictionaryGetValue(disk, CFSTR("Writable")) == kCFBooleanFalse &&
#endif
           CFDictionaryGetValue(part, CFSTR("Leaf")) == kCFBooleanTrue &&
           text(part, CFSTR("Content Hint"), kind) && text(part, CFSTR("UUID"), value) &&
           number(part, CFSTR("Preferred Block Size"), target->sector) &&
           number(disk, CFSTR("Preferred Block Size"), target->sector) &&
           number(disk, CFSTR("Size"), target->parent) &&
           number(part, CFSTR("Base"), target->start) && number(part, CFSTR("Size"), target->length);
}

static int block_node(int fd, char *path, struct stat *st) {
    struct stat node;
    int flags = fcntl(fd, F_GETFL);
#ifdef LINXNU_MEDIA_WRITE
    if (!(flags & O_SYNC)) return 0;
    const int mode = O_RDWR;
#else
    const int mode = O_RDONLY;
#endif
    return geteuid() && flags >= 0 && (flags & (O_ACCMODE | O_APPEND | O_EVTONLY)) == mode &&
           !fstat(fd, st) && S_ISBLK(st->st_mode) && !fcntl(fd, F_GETPATH, path) &&
           !strncmp(path, "/dev/disk", 9) &&
#ifndef LINXNU_INTERNAL_MEDIA
           path[9] != '0' &&
#endif
           !lstat(path, &node) && S_ISBLK(node.st_mode) && node.st_rdev == st->st_rdev &&
           node.st_ino == st->st_ino && node.st_dev == st->st_dev;
}

static int geometry(int fd, unsigned int sector, unsigned long length) {
    uint64_t blocks = 0;
    uint32_t size = 0;
#ifdef LINXNU_MEDIA_WRITE
    uint32_t writable = 0;
    if (ioctl(fd, DKIOCISWRITABLE, &writable) || writable != 1) return 0;
#elif !defined(LINXNU_INTERNAL_MEDIA)
    uint32_t writable = 1;
    if (ioctl(fd, DKIOCISWRITABLE, &writable) || writable) return 0;
#endif
    return sector && !(length % sector) && !ioctl(fd, DKIOCGETBLOCKSIZE, &size) && size == sector &&
           !ioctl(fd, DKIOCGETBLOCKCOUNT, &blocks) && blocks == length / size;
}

#ifdef LINXNU_DIRECT_TEST
int linxnu_pair_live(int whole, int slice, const struct volume_selection *target) {
    char path[MAXPATHLEN];
    return !fcntl(whole, F_GETPATH, path) && !strncmp(path, "/dev/disk", 9) &&
           path[9] >= '1' && path[9] <= '9' && !path[9 + strspn(path + 9, "0123456789")] &&
           unmounted(path + 5) && geometry(whole, target->sector, target->parent) &&
           geometry(slice, target->sector, target->length);
}

static int same_parent(int fd, const char *name, io_registry_entry_t disk, CFDictionaryRef props,
                       unsigned long *saved) {
    char path[MAXPATHLEN];
    struct stat st;
    if (!block_node(fd, path, &st) || strcmp(path + 5, name) ||
        !number(props, CFSTR("BSD Major"), major(st.st_rdev)) ||
        !number(props, CFSTR("BSD Minor"), minor(st.st_rdev))) return 0;
    CFMutableDictionaryRef match = IOBSDNameMatching(kIOMainPortDefault, 0, name);
    if (!match) return 0;
    io_service_t parent = IOServiceGetMatchingService(kIOMainPortDefault, match);
    if (!parent) return 0;
    uint64_t serial = 0;
    int ok = IOObjectIsEqualTo(parent, disk) && !IORegistryEntryGetRegistryEntryID(parent, &serial) &&
             serial && (!*saved || *saved == serial);
    if (ok) *saved = (unsigned long)serial;
    IOObjectRelease(parent);
    return ok;
}

unsigned long linxnu_pair(int whole_fd, int fd, const struct volume_selection *target, unsigned long *saved) {
#elif defined(LINXNU_MEDIA_READER)
unsigned long linxnu_media_identity(int fd, const struct volume_selection *target, int claim) {
#else
unsigned long linxnu_attachment(int fd, const struct volume_selection *target) {
#endif
    struct stat st;
    char path[MAXPATHLEN], parent[32];
    if (!block_node(fd, path, &st)) return 0;
    const char *name = path + 5;
    size_t n = 4 + strspn(name + 4, "0123456789");
    if (n == 4 || (name[4] == '0' && n != 5) || n >= sizeof parent ||
        name[n] != 's' || name[n + 1] < '1' || name[n + 1] > '9' ||
        name[n + 1 + strspn(name + n + 1, "0123456789")]) return 0;
#if defined(LINXNU_MEDIA_WRITE) && defined(LINXNU_MEDIA_FIXTURE)
#ifdef LINXNU_AURORA_FIXTURE
    if (target->sector != 4096 || target->length != 4822401024ul) return 0;
    enum partition_kind expected = PARTITION_ARM64_ROOT;
#else
    if (target->length != (256ul << 20) && target->length != (512ul << 20)) return 0;
    enum partition_kind expected = target->sector == 4096 && target->length == (256ul << 20)
                                       ? PARTITION_ARM64_ROOT : PARTITION_DATA;
#endif
    if (strcmp(name + n, "s2") ||
        (target->sector != 512 && target->sector != 4096) || target->kind != expected ||
        (target->id[7] >> 4) != 4 || (target->id[8] & 0xc0) != 0x80 ||
        target->start != (2ul << 20) ||
        target->parent != target->length + (3ul << 20)) return 0;
#endif
    memcpy(parent, name, n);
    parent[n] = 0;
    CFMutableDictionaryRef match = IOBSDNameMatching(kIOMainPortDefault, 0, name);
    if (!match) return 0;
    io_service_t part = IOServiceGetMatchingService(kIOMainPortDefault, match);
    if (!part) return 0;
    io_registry_entry_t scheme = IO_OBJECT_NULL, disk = IO_OBJECT_NULL;
    CFMutableDictionaryRef child = NULL, whole = NULL;
    uint64_t serial = 0;
    int ok = attachment_check(IOObjectConformsTo(part, "IOMedia") &&
                   !IORegistryEntryGetParentEntry(part, kIOServicePlane, &scheme) &&
                   IOObjectConformsTo(scheme, "IOGUIDPartitionScheme") &&
                   !IORegistryEntryGetParentEntry(scheme, kIOServicePlane, &disk) &&
                   IOObjectConformsTo(disk, "IOMedia"), "ancestry") && transport(disk) &&
             attachment_check(!IORegistryEntryCreateCFProperties(part, &child, NULL, 0) && child &&
                   !IORegistryEntryCreateCFProperties(disk, &whole, NULL, 0) && whole &&
                   matches(child, whole, st.st_rdev, name, parent, target), "metadata") &&
#ifdef LINXNU_INTERNAL_MEDIA
             attachment_check(unmounted(name), "mounts") &&
#else
             attachment_check(unmounted(parent), "mounts") &&
#endif
             attachment_check(geometry(fd, target->sector, target->length), "geometry") &&
             attachment_check(!IORegistryEntryGetRegistryEntryID(part, &serial) && serial, "identity");
#ifdef LINXNU_MEDIA_READER
    if (ok && claim) ok = attachment_check(linxnu_lease_begin(part, serial, unmounted), "claim");
#endif
#ifdef LINXNU_DIRECT_TEST
    if (ok) ok = attachment_check(!strcmp(name + n, "s2") && whole_fd != fd &&
                    same_parent(whole_fd, parent, disk, whole, saved) && serial != *saved &&
                    geometry(whole_fd, target->sector, target->parent), "parent");
#endif
    if (whole) CFRelease(whole);
    if (child) CFRelease(child);
    if (disk) IOObjectRelease(disk);
    if (scheme) IOObjectRelease(scheme);
    IOObjectRelease(part);
    return ok ? (unsigned long)serial : 0;
}
