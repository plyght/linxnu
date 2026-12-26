#ifdef LINXNU_DESKTOP
#include "../macos/events.c"
#include <assert.h>

enum { UNIT = 16384, CAPACITY = 8 * UNIT + 327, PUNCH = 3 };
static const char object_name[] = "linxnu-range";

static int range_access(word address, word length, int writing) {
    return !writing && length == 1 && address >= (word)object_name &&
           address - (word)object_name < sizeof object_name;
}

static long issue(const word *args) {
    long value;
    assert(desktop_events_call(args, range_access, &value));
    return value;
}

#define REQUEST(nr, ...) issue((word[9]){__VA_ARGS__, [8] = (nr)})

static unsigned sample(void) {
    static unsigned state = 0x423a31db;
    state ^= state << 13;
    state ^= state >> 17;
    state ^= state << 5;
    return state;
}

static long long blocks(int fd) {
    struct stat info;
    assert(!fsync(fd) && !fstat(fd, &info) && info.st_size == CAPACITY);
    return (long long)info.st_blocks;
}

int main(void) {
    int peer;
    assert(desktop_events_start() && desktop_wayland_pair(&peer) >= 0);
    int fd = (int)REQUEST(279, (word)object_name, 3);
    assert(fd >= 0 && !REQUEST(46, fd, CAPACITY));
    int handle = lookup(fd)->handle;
    assert(!REQUEST(47, fd, PUNCH, 0, 1));
    unsigned char *actual = (void *)REQUEST(222, 0, CAPACITY, 3, 1, fd, 0);
    unsigned char *alias = (void *)REQUEST(222, 0, CAPACITY - UNIT, 1, 1, fd, UNIT);
    unsigned char *early = (void *)REQUEST(222, 0, UNIT, 3, 2, fd, 2 * UNIT);
    assert((long)actual > 0 && (long)alias > 0 && (long)early > 0);
    memset(actual, 0x53, CAPACITY);
    early[0] = 0x61;
    unsigned char adjacent = early[1];
    printf("Private view created before shared write, adjacent byte %u\n", adjacent);
    fflush(stdout);
    assert(!msync(actual, CAPACITY, MS_SYNC));
    unsigned char *copy = (void *)REQUEST(222, 0, UNIT, 3, 2, fd, 2 * UNIT);
    assert((long)copy > 0 && copy[0] == 0x53 && copy[1] == 0x53);
    copy[0] = 0x62;
    long long before = blocks(handle);
    assert(early[0] == 0x61 && early[1] == adjacent);
    assert(copy[0] == 0x62 && copy[1] == 0x53);
    assert(!REQUEST(47, fd, PUNCH, 0, CAPACITY));
    long long after = blocks(handle);
    printf("Shared file allocation before and after discard %lld and %lld bytes\n", before * 512, after * 512);
    fflush(stdout);
    assert(early[0] == 0x61 && early[1] == adjacent);
    assert(copy[0] == 0x62 && copy[1] == 0x53);
    for (unsigned i = 0; i < CAPACITY; ++i) assert(!actual[i]);
#ifdef __linux__
    int native = memfd_create(object_name, MFD_ALLOW_SEALING | MFD_CLOEXEC);
    assert(native >= 0 && !ftruncate(native, CAPACITY));
    unsigned char *reference = mmap(NULL, CAPACITY, PROT_READ | PROT_WRITE, MAP_SHARED, native, 0);
    assert(reference != MAP_FAILED);
#else
    static unsigned char reference[CAPACITY];
#endif
    unsigned sizes[] = {1, 4095, 4096, 4097, UNIT - 1, UNIT, UNIT + 1, 3 * UNIT + 9, CAPACITY, CAPACITY + 1};
    for (int i = 0; i < 2048; ++i) {
        unsigned byte = 1 + sample() % 255;
        memset(actual, byte, CAPACITY);
        memset(reference, byte, CAPACITY);
        unsigned start = sample() % (CAPACITY + UNIT);
        unsigned length = i % 2 ? sample() % CAPACITY + 1 : sizes[sample() % 10];
        if (i % 5 == 0) start &= ~(UNIT - 1);
#ifdef __linux__
        assert(!fallocate(native, FALLOC_FL_KEEP_SIZE | FALLOC_FL_PUNCH_HOLE, start, length));
#else
        if (start < CAPACITY)
            memset(reference + start, 0, length < CAPACITY - start ? length : CAPACITY - start);
#endif
        assert(!REQUEST(47, fd, PUNCH, start, length));
        assert(!memcmp(actual, reference, CAPACITY));
        assert(!memcmp(alias, reference + UNIT, CAPACITY - UNIT));
        assert(early[0] == 0x61 && early[1] == adjacent);
        assert(copy[0] == 0x62 && copy[1] == 0x53);
        assert(REQUEST(62, fd, 0, SEEK_END) == CAPACITY);
    }
    assert(!REQUEST(215, (word)actual, CAPACITY));
    assert(!REQUEST(215, (word)alias, CAPACITY - UNIT));
    assert(!REQUEST(215, (word)copy, UNIT));
    assert(!REQUEST(215, (word)early, UNIT));
    assert(!REQUEST(57, fd) && !close(peer));
#ifdef __linux__
    assert(!munmap(reference, CAPACITY) && !close(native));
#endif
    desktop_events_reset();
    puts("PASS 2048 aligned, unaligned and EOF discards across two shared views and a private copy");
}
#endif
