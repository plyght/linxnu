#if defined(__linux__) && defined(LINXNU_CLIENT_EGL)
#define _GNU_SOURCE
#include "../macos/events.h"
#include "../macos/channel.h"
#include <assert.h>
#include <stdio.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/time.h>

typedef unsigned long word;
static const char name[] = "client-wayland-egl";
enum { PAGE = 16384 };

static int readable(word address, word length, int write) {
    return !write && length == 1 && address >= (word)name && address - (word)name < sizeof name;
}

static long call(word nr, word first, word second, word third) {
    word args[9] = {first, second, third, 0, 0, 0, 0, 0, nr};
    long result;
    assert(desktop_events_call(args, readable, &result));
    return result;
}

static int guest(int flags, int seals) {
    int fd = (int)call(279, (word)name, flags, 0);
    assert(fd >= 0 && !call(25, fd, 1033, seals));
    return fd;
}

static int resize(int fd, long size) {
    return (int)call(46, fd, size, 0);
}

static long punch(int fd) {
    word args[9] = {(word)fd, FALLOC_FL_PUNCH_HOLE | FALLOC_FL_KEEP_SIZE, 0, PAGE, [8] = 47};
    long result;
    assert(desktop_events_call(args, readable, &result));
    return result;
}

static void check_pool_hole(int channel) {
    int guest_fd = guest(3, 3);
    int host = memfd_create("pool-hole", MFD_CLOEXEC | MFD_ALLOW_SEALING);
    assert(host >= 0 && !ftruncate(host, PAGE) && desktop_share(channel, 'P', host, -1));
    uint32_t size;
    assert(!resize(guest_fd, PAGE) && recv(channel, &size, sizeof size, MSG_DONTWAIT) == sizeof size && size == PAGE);
    struct stat before, after;
    unsigned char *bytes = mmap(NULL, PAGE, PROT_READ | PROT_WRITE, MAP_SHARED, host, 0);
    assert(bytes != MAP_FAILED);
    memset(bytes, 0x45, PAGE);
    assert(!fstat(host, &before) && before.st_blocks > 0);
    assert(!punch(guest_fd) && !fstat(host, &after) && after.st_size == PAGE);
    if (sysconf(_SC_PAGESIZE) <= PAGE) assert(!after.st_blocks);
    for (unsigned i = 0; i < PAGE; ++i) assert(!bytes[i]);
    bytes[0] = 0x32;
    assert(!munmap(bytes, PAGE) && !fcntl(host, F_ADD_SEALS, F_SEAL_WRITE));
    unsigned char value;
    assert(punch(guest_fd) == -1 && pread(host, &value, 1, 0) == 1 && value == 0x32);
    assert(!call(57, guest_fd, 0, 0) && !close(host));
    assert(punch(guest_fd) == -9);
    puts("PASS shared pool hole punching, live aliases and host write seal");
}

static int wrong_size(int fd, long size) {
    return resize(fd, size - 1);
}

static int wrong_fd(int fd, long size) {
    return resize(fd + 1, size);
}

static uint32_t request(int socket) {
    uint32_t value;
    assert(recv(socket, &value, sizeof value, MSG_DONTWAIT) == sizeof value);
    return value;
}

int main(void) {
    int display[2], pool[2];
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, display));
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, pool));
    struct timeval timeout = {1, 0};
    assert(!setsockopt(pool[0], SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout));
    assert(desktop_events_start() && desktop_wayland_attach(display[0], pool[0]) >= 0);
    check_pool_hole(pool[1]);
    size_t span = 0;
    int fd = guest(3, 3), other = guest(3, 3);
    assert(other == fd + 1);
    assert(desktop_client_frame(fd, 0, resize, &span) < 0);
    assert(desktop_client_frame(fd, 1ul << 29, resize, &span) < 0);
    assert(desktop_client_frame(fd, 10, wrong_size, &span) < 0);
    assert(desktop_client_frame(fd, 10, wrong_fd, &span) < 0);
    assert(desktop_client_frame(guest(2, 3), 10, resize, &span) < 0);
    assert(desktop_client_frame(guest(3, 2), 10, resize, &span) < 0);
    int copy = (int)call(23, fd, 0, 0);
    assert(copy >= 0 && desktop_client_frame(fd, 10, resize, &span) < 0);
    assert(!span && !call(57, copy, 0, 0));
    int host = memfd_create("qt-frame", MFD_CLOEXEC);
    assert(host >= 0 && !ftruncate(host, PAGE));
    assert(desktop_share(pool[1], 'P', host, -1));
    assert(!resize(other, PAGE) && request(pool[1]) == PAGE);
    assert(desktop_share(pool[1], 'P', host, -1));
    assert(desktop_client_frame(fd, 10, resize, &span) < 0 && !span);
    assert(request(pool[1]) == ((1u << 31) | PAGE));
    assert(!call(57, other, 0, 0) && desktop_share(pool[1], 'P', host, -1));
    assert(desktop_client_frame(fd, PAGE + 1, resize, &span) < 0 && !span);
    assert(request(pool[1]) == ((1u << 31) | (2 * PAGE)));
    assert(desktop_share(pool[1], 'P', host, -1));
    int alias = desktop_client_frame(fd, 10, resize, &span);
    assert(alias >= 0 && span == PAGE && (fcntl(alias, F_GETFD) & FD_CLOEXEC));
    assert(request(pool[1]) == ((1u << 31) | PAGE));
    assert(call(25, fd, 1034, 0) == 7 && resize(fd, PAGE + 1) < 0);
    assert(desktop_client_frame(fd, 10, resize, &span) < 0);
    assert(!close(alias) && !close(host) && !call(57, fd, 0, 0));
    desktop_events_reset();
    assert(!close(display[0]) && !close(display[1]) && !close(pool[0]) && !close(pool[1]));
    puts("PASS Qt frame grants require a fresh sealed descriptor, exact bounds and a distinct pool");
    return 0;
}
#endif
