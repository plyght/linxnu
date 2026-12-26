#include "../core/volume.h"
#if !defined(__APPLE__) || !defined(LINXNU_ROOT) || !defined(LINXNU_MEDIA_READER) || \
    defined(LINXNU_BLOCK_WRITES) != defined(LINXNU_MEDIA_WRITE) || \
    defined(LINXNU_MEDIA_WRITE) != defined(LINXNU_PERSISTENCE)
#error The media lease requires the macOS selected partition service
#endif
#include <CoreFoundation/CoreFoundation.h>
#include <DiskArbitration/DiskArbitration.h>
#include <IOKit/IOKitLib.h>
#include <dispatch/dispatch.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <time.h>

static struct {
    io_service_t media;
    uint64_t serial;
    DADiskRef disk;
    DADissenterRef busy;
    int (*unmounted)(const char *);
    int pending, held, invalid, clean;
    atomic_int started, stop;
    atomic_uint_fast64_t deadline;
    dispatch_semaphore_t ready, done;
    pthread_t worker;
} lease;

static void invalidate(void) {
    lease.invalid = 1;
    atomic_store(&lease.deadline, 0);
}

static int same_disk(DADiskRef disk) {
    if (!disk || !CFEqual(lease.disk, disk)) return 0;
    io_service_t media = DADiskCopyIOMedia(disk);
    if (!media) return 0;
    uint64_t serial = 0;
    int ok = IOObjectIsEqualTo(media, lease.media) &&
             !IORegistryEntryGetRegistryEntryID(media, &serial) && serial == lease.serial;
    IOObjectRelease(media);
    return ok;
}

static int description(DADiskRef disk) {
    if (!same_disk(disk)) return -1;
    CFDictionaryRef desc = DADiskCopyDescription(disk);
    if (!desc) return 0;
    int ok = CFDictionaryGetValue(desc, kDADiskDescriptionMediaWholeKey) == kCFBooleanFalse &&
             CFDictionaryGetValue(desc, kDADiskDescriptionMediaLeafKey) == kCFBooleanTrue &&
             !CFDictionaryContainsKey(desc, kDADiskDescriptionVolumePathKey);
#ifdef LINXNU_MEDIA_WRITE
    const char *name = DADiskGetBSDName(disk);
    CFTypeRef encrypted = CFDictionaryGetValue(desc, kDADiskDescriptionMediaEncryptedKey);
    ok = ok && CFDictionaryGetValue(desc, kDADiskDescriptionMediaWritableKey) == kCFBooleanTrue &&
         (!encrypted || encrypted == kCFBooleanFalse) && name && lease.unmounted(name);
#elif defined(LINXNU_MEDIA_FIXTURE)
    ok = ok && CFDictionaryGetValue(desc, kDADiskDescriptionMediaWritableKey) == kCFBooleanFalse;
#endif
    CFRelease(desc);
    return ok ? 1 : -1;
}

static void disappeared(DADiskRef disk, void *context) {
    (void)context;
    if (CFEqual(disk, lease.disk)) invalidate();
}

static void changed(DADiskRef disk, CFArrayRef keys, void *context) {
    (void)keys;
    (void)context;
    if (CFEqual(disk, lease.disk) && description(disk) != 1) invalidate();
}

static DADissenterRef deny_release(DADiskRef disk, void *context) {
    (void)context;
    if (!same_disk(disk)) {
        invalidate();
        return NULL;
    }
    return (DADissenterRef)CFRetain(lease.busy);
}

#ifdef LINXNU_MEDIA_WRITE
static int block_mount(DASessionRef session) {
    const char *name = DADiskGetBSDName(lease.disk);
    if (!name) return 0;
    CFStringRef bsd = CFStringCreateWithCString(NULL, name, kCFStringEncodingASCII);
    if (!bsd) return 0;
    const void *key = kDADiskDescriptionMediaBSDNameKey, *value = bsd;
    CFDictionaryRef match = CFDictionaryCreate(NULL, &key, &value, 1,
                                                &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFRelease(bsd);
    if (!match) return 0;
    DARegisterDiskMountApprovalCallback(session, match, deny_release, NULL);
    CFRelease(match);
    return 1;
}
#endif

static void claimed(DADiskRef disk, DADissenterRef error, void *context) {
    (void)context;
    if (!lease.pending || error || !same_disk(disk)) invalidate();
    lease.held = !error;
    lease.pending = 0;
}

static int service(void) {
    SInt32 reason = CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.2, 1);
    return !lease.invalid && (reason == kCFRunLoopRunHandledSource || reason == kCFRunLoopRunTimedOut);
}

static int refresh(void) {
    if (!lease.held || lease.invalid || description(lease.disk) != 1 || !DADiskIsClaimed(lease.disk)) return 0;
    uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    uint64_t previous = atomic_load(&lease.deadline);
    if (!now || (previous && now >= previous)) return 0;
    atomic_store(&lease.deadline, now + 2 * NSEC_PER_SEC);
    return 1;
}

static int acquire(DASessionRef session) {
    lease.disk = DADiskCreateFromIOMedia(NULL, session, lease.media);
    lease.busy = DADissenterCreate(NULL, (DAReturn)kDAReturnBusy, NULL);
    if (!lease.disk || !lease.busy) return 0;
    DARegisterDiskDisappearedCallback(session, NULL, disappeared, NULL);
    DARegisterDiskDescriptionChangedCallback(session, NULL, NULL, changed, NULL);
#ifdef LINXNU_MEDIA_WRITE
    if (!block_mount(session)) return 0;
#endif
    int status;
    while (!(status = description(lease.disk))) {
        if (atomic_load(&lease.stop) || !service()) return 0;
    }
    if (status < 0 || lease.invalid || atomic_load(&lease.stop)) return 0;
#ifndef LINXNU_MEDIA_FIXTURE
    if (DADiskIsClaimed(lease.disk)) return 0;
#endif
    lease.pending = 1;
    DADiskClaim(lease.disk, kDADiskClaimOptionDefault, deny_release, NULL, claimed, NULL);
    while (lease.pending) {
        if (atomic_load(&lease.stop) || !service()) return 0;
    }
    return refresh();
}

static void *serve(void *context) {
    (void)context;
    DASessionRef session = DASessionCreate(NULL);
    if (session) DASessionScheduleWithRunLoop(session, CFRunLoopGetCurrent(), kCFRunLoopDefaultMode);
    int active = session && acquire(session);
    dispatch_semaphore_signal(lease.ready);
    while (active && !atomic_load(&lease.stop)) active = service() && refresh();
    atomic_store(&lease.deadline, 0);
#ifdef LINXNU_MEDIA_WRITE
    while (lease.held && !atomic_load(&lease.stop)) {
        SInt32 reason = CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.2, 1);
        if (reason != kCFRunLoopRunHandledSource && reason != kCFRunLoopRunTimedOut) break;
    }
#endif
    if (lease.held && same_disk(lease.disk)) {
        int valid = active && !lease.invalid && description(lease.disk) == 1 && DADiskIsClaimed(lease.disk);
        DADiskUnclaim(lease.disk);
        lease.clean = valid && !DADiskIsClaimed(lease.disk);
    }
    if (session) DASessionUnscheduleFromRunLoop(session, CFRunLoopGetCurrent(), kCFRunLoopDefaultMode);
    if (lease.busy) CFRelease(lease.busy);
    if (lease.disk) CFRelease(lease.disk);
    if (session) CFRelease(session);
    IOObjectRelease(lease.media);
    dispatch_semaphore_signal(lease.done);
    return NULL;
}

int linxnu_lease_live(void) {
    uint64_t now = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    return now && !atomic_load(&lease.stop) && now < atomic_load(&lease.deadline);
}

int linxnu_lease_end(void) {
    if (!lease.done || atomic_exchange(&lease.stop, 1)) return 0;
    if (dispatch_semaphore_wait(lease.done, dispatch_time(DISPATCH_TIME_NOW, 4 * NSEC_PER_SEC))) {
        pthread_detach(lease.worker);
        return 0;
    }
    int joined = !pthread_join(lease.worker, NULL);
    dispatch_release(lease.ready);
    dispatch_release(lease.done);
    lease.ready = lease.done = NULL;
    return joined && lease.clean;
}

int linxnu_lease_begin(io_service_t media, uint64_t serial, int (*unmounted)(const char *)) {
    if (!media || !serial || !unmounted || atomic_exchange(&lease.started, 1) || IOObjectRetain(media)) return 0;
    lease.media = media;
    lease.serial = serial;
    lease.unmounted = unmounted;
    lease.ready = dispatch_semaphore_create(0);
    lease.done = dispatch_semaphore_create(0);
    if (!lease.ready || !lease.done || pthread_create(&lease.worker, NULL, serve, NULL)) {
        if (lease.ready) dispatch_release(lease.ready);
        if (lease.done) dispatch_release(lease.done);
        lease.ready = lease.done = NULL;
        IOObjectRelease(media);
        return 0;
    }
    if (!dispatch_semaphore_wait(lease.ready, dispatch_time(DISPATCH_TIME_NOW, 21 * NSEC_PER_SEC)) &&
        linxnu_lease_live()) return 1;
    linxnu_lease_end();
    return 0;
}
