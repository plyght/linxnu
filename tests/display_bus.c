#ifdef LINXNU_DESKTOP_COMMANDS
#include "../threads/runtime.c"
#include "../macos/session.h"
#include <assert.h>
#include <stdlib.h>
#include <sys/wait.h>

const slot bundle_count = 0;
static word limit[2];
enum { NONBLOCK = 2048, CLOEXEC = 524288 };
struct endpoint { uint16_t family; char path[108]; };

static int accessible(word address, word size, int writing) {
    return address > (word)(1 + writing) && address + size > address;
}

static long issue(const word *args) {
    long result;
    assert(desktop_events_call(args, accessible, &result));
    return result;
}

#define REQUEST(nr, ...) issue((word[9]){__VA_ARGS__, [8] = (nr)})

static int stream(void) {
    int fd = (int)REQUEST(198, 1, 1 | NONBLOCK | CLOEXEC, 0);
    assert(fd >= SESSION_MAX && (word)fd < limit[0]);
    return fd;
}

static void readable(int fd) {
    struct { int32_t fd; int16_t events, revents; } item = {fd, 1, 0};
    long timeout[] = {5, 0};
    assert(REQUEST(73, (word)&item, 1, (word)timeout) == 1 && (item.revents & 1));
}

static void address(int fd, int call, const struct endpoint *expected, uint32_t size) {
    struct endpoint actual;
    uint32_t n = sizeof actual;
    assert(!REQUEST(call, fd, (word)&actual, (word)&n));
    assert(n == size && !memcmp(&actual, expected, size));
}

static void credentials(int fd, pid_t pid) {
    int32_t owner[3] = {0};
    uint32_t n = sizeof owner;
    assert(!REQUEST(209, fd, 1, 17, (word)owner, (word)&n) && n == sizeof owner);
    assert(owner[0] == pid && owner[1] == 1100 && owner[2] == 1101);
}

static void exchange_display(const struct endpoint *target, uint32_t size) {
    int listener = stream(), client = stream();
    assert(!REQUEST(200, listener, (word)target, size));
    assert(REQUEST(200, client, (word)target, size) == -98);
    assert(!REQUEST(201, listener, 1));
    address(listener, 204, target, size);
    assert(REQUEST(242, listener, 0, 0, NONBLOCK) == -11);
    pid_t pid = fork();
    assert(pid >= 0);
    char data[4];
    if (!pid) {
        alarm(10);
        assert(!REQUEST(57, listener));
        assert(!REQUEST(203, client, (word)target, size));
        address(client, 205, target, size);
        credentials(client, getppid());
        assert(REQUEST(64, client, (word)"ping", 4) == 4);
        readable(client);
        assert(REQUEST(63, client, (word)data, 4) == 4 && !memcmp(data, "pong", 4));
        assert(!REQUEST(57, client));
        _exit(0);
    }
    readable(listener);
    struct endpoint from;
    uint32_t n = sizeof from;
    int fd = (int)REQUEST(242, listener, (word)&from, (word)&n, NONBLOCK | CLOEXEC);
    assert(fd >= SESSION_MAX && (word)fd < limit[0] && n == 2 && from.family == 1);
    assert(REQUEST(25, fd, 1) == 1 && (REQUEST(25, fd, 3) & NONBLOCK));
    address(fd, 204, target, size);
    address(fd, 205, target, 2);
    credentials(fd, pid);
    readable(fd);
    assert(REQUEST(63, fd, (word)data, 4) == 4 && !memcmp(data, "ping", 4));
    assert(REQUEST(64, fd, (word)"pong", 4) == 4);
    int status;
    assert(waitpid(pid, &status, 0) == pid && WIFEXITED(status) && !WEXITSTATUS(status));
    assert(!REQUEST(57, fd) && !REQUEST(57, listener));
    assert(REQUEST(203, client, (word)target, size) == -111);
    assert(!REQUEST(200, client, (word)target, size) && !REQUEST(57, client));
}

int main(int argc, char **argv) {
    alarm(20);
    assert(argc == 2);
    int channel = atoi(argv[1]);
    assert(channel >= 3 && desktop_events_start());
    assert(!session_begin(channel, SESSION_SCRIPT, accessible, 0));
    desktop_identity(1100, 1101);
    assert(!REQUEST(261, 0, 7, 0, (word)limit) && limit[0] == limit[1]);
    assert(!REQUEST(261, getpid(), 7, (word)limit, 0));
    word reduced[] = {SESSION_MAX, SESSION_MAX};
    assert(REQUEST(261, 0, 7, (word)reduced, 0) == -1);
    const struct endpoint path = {1, "/tmp/.X11-unix/X0"}, abstract = {1, "\0/tmp/.X11-unix/X15"};
    int fd = stream();
    assert(REQUEST(200, fd, (word)&path, sizeof path) == -2);
    desktop_command_requests(channel, getppid(), SESSION_BUS | SESSION_NIRI | SESSION_WAYLAND);
    const struct endpoint invalid[] = {{1, "/tmp/.X11-unix/X16"}, {1, "/tmp/.X11-unix/X00"},
                                       {1, "/tmp/.X11-unix/X1a"}, {1, "/tmp/X0"}, {1, "\0/tmp/.X11-unix/X2\0a"}};
    for (unsigned i = 0; i < sizeof invalid / sizeof *invalid; ++i) {
        assert(REQUEST(200, fd, (word)&invalid[i], sizeof invalid[i]) < 0);
        assert(REQUEST(203, fd, (word)&invalid[i], sizeof invalid[i]) < 0);
    }
    assert(!REQUEST(57, fd));
    exchange_display(&path, 3 + strlen(path.path));
    exchange_display(&abstract, 3 + strlen(abstract.path + 1));
    desktop_events_reset();
    assert(!close(channel));
    for (int i = 0; i < 3; ++i) assert(!session_call((word[9]){(word)i, [8] = 57}));
    puts("PASS private X11 pathname and abstract streams, peer identities, poll, accept4 and descriptor limits");
    return 0;
}
#endif
