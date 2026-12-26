#include "../macos/session.h"
#include "../core/host.h"
#include "../macos/disposition.h"
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

static struct packet request;
static int receive(int fd, slot nr, slot x, slot y, slot z, size_t count) {
    if (session_transfer(fd, &request, offsetof(struct packet, bytes), 0) ||
        request.nr != nr || request.arg[0] != x || request.arg[1] != y ||
        request.arg[2] != z || request.arg[3] || request.arg[4] || request.size != count ||
        count > SESSION_IO || session_transfer(fd, request.bytes, count, 0)) return -1;
    return 0;
}

static int answer(int fd, long result, slot size) {
    struct reply response = {result, size};
    return session_transfer(fd, &response, sizeof response, 1) ||
           session_transfer(fd, request.bytes, size, 1);
}

static int server(int fd) {
    const char path[] = "/etc/xdg/niri/config.kdl";
    if (receive(fd, 437, -100, 04000, 5, sizeof path) ||
        memcmp(request.bytes, path, sizeof path) || answer(fd, 11, 0)) return __LINE__;
    const slot sizes[] = {64, 63, 65, 64, 64, 0};
    const long results[] = {0, 0, 0, 1, -9, -9};
    for (size_t i = 0; i < sizeof sizes / sizeof *sizes; ++i) {
        if (receive(fd, SESSION_DIGEST, 11, SESSION_PART + 1, 0, 0)) return __LINE__;
        memset(request.bytes, 0xa5, sizes[i]);
        if (answer(fd, results[i], sizes[i])) return __LINE__;
    }
    for (int i = 0; i < 2; ++i) {
        if (receive(fd, 63, 11, SESSION_IO, 0, 0)) return __LINE__;
        memset(request.bytes, i + 1, SESSION_IO);
        if (answer(fd, SESSION_IO, SESSION_IO)) return __LINE__;
    }
    if (receive(fd, 67, 11, SESSION_IO, 81, 0) || answer(fd, 27, 27)) return __LINE__;
    if (receive(fd, 63, 11, 3, 0, 0) || answer(fd, 4, 4)) return __LINE__;
    if (receive(fd, 63, 11, 3, 0, 0) || answer(fd, 3, 1)) return __LINE__;
    if (receive(fd, 80, 11, 0, 0, 0) || answer(fd, 0, 127)) return __LINE__;
    if (receive(fd, 44, 11, 0, 0, 0) || answer(fd, -9, 0)) return __LINE__;
    for (slot n = 119; n <= 120; ++n) {
        if (receive(fd, 43, -100, 0, 0, 2) || memcmp(request.bytes, "/", 2)) return __LINE__;
        memset(request.bytes, 0x5a, n);
        if (answer(fd, 0, n)) return __LINE__;
    }
    if (receive(fd, 56, -100, 040000, 0, 2) || memcmp(request.bytes, "/", 2) ||
        answer(fd, 15, 0)) return __LINE__;
    if (receive(fd, 25, 15, 3, 0, 0) || answer(fd, 040000, 0)) return __LINE__;
    unsigned long expected[] = {1, 0, 0, 0};
    if (receive(fd, 25, 15, 5, 0, 32) || memcmp(request.bytes, expected, 32)) return __LINE__;
    request.bytes[0] = 2;
    if (answer(fd, 0, 32)) return __LINE__;
    for (slot nr = 172; nr <= 178; ++nr)
        if (receive(fd, nr, 0, 0, 0, 0) || answer(fd, 1, 0)) return __LINE__;
    return 0;
}

static int validate(slot start, slot bytes, int writing) {
    (void)writing;
    return start && bytes == 32;
}

static int client(int fd) {
    if (root_client_start(-1) != -1 || root_client_start(fd) || !root_client_start(fd))
        return __LINE__;
    long invalid[6] = {-100, 0};
    if (lkl_syscall(56, invalid) != -14) return __LINE__;
    long wrap[6] = {11, -1, 2};
    if (lkl_syscall(63, wrap) != -14) return __LINE__;
    slot how[] = {04000, 0, 5};
    long args[6] = {-100, (long)"relative", (long)how, sizeof how};
    if (lkl_syscall(437, args) != -22) return __LINE__;
    args[1] = (long)"/etc/xdg/niri/config.kdl";
    how[0] = 2;
    if (lkl_syscall(437, args) != -22) return __LINE__;
    how[0] = 04000;
    how[2] = 4;
    if (lkl_syscall(437, args) != -22) return __LINE__;
    how[2] = 5;
    how[1] = 0644;
    if (lkl_syscall(437, args) != -22) return __LINE__;
    how[1] = 0;
    if (lkl_syscall(437, args) != 11) return __LINE__;
    unsigned char hashes[64] = {0};
    const slot length = SESSION_PART + 1;
    if (root_client_digests(SESSION_MAX, length, hashes, 64) != -9 ||
        root_client_digests(11, length, NULL, 64) != -14 ||
        root_client_digests(11, 0, hashes, 0) != -22 ||
        root_client_digests(11, SESSION_FILE + 1, hashes, 64) != -22 ||
        root_client_digests(11, length, hashes, 32) != -22 ||
        lkl_syscall(SESSION_DIGEST, args) != -38 ||
        root_client_digests(11, length, hashes, 64)) return __LINE__;
    for (size_t i = 0; i < sizeof hashes; ++i) if (hashes[i] != 0xa5) return __LINE__;
    memset(hashes, 0, sizeof hashes);
    for (int i = 0; i < 5; ++i)
        if (root_client_digests(11, length, hashes, 64) != (i == 4 ? -9 : -5)) return __LINE__;
    for (size_t i = 0; i < sizeof hashes; ++i) if (hashes[i]) return __LINE__;
    unsigned char data[65536];
    long io[6] = {11, (long)data, sizeof data, 81};
    if (lkl_syscall(63, io) != 65536) return __LINE__;
    for (slot i = 0; i < sizeof data; ++i)
        if (data[i] != 1 + i / SESSION_IO) return __LINE__;
    if (lkl_syscall(67, io) != 27 || data[26] != 2 || data[27] != 1) return __LINE__;
    memset(data, 0, sizeof data);
    io[2] = 3;
    if (lkl_syscall(63, io) != -5 || lkl_syscall(63, io) != -5 ||
        lkl_syscall(80, io) != -5 || lkl_syscall(44, io) != -9) return __LINE__;
    for (slot i = 0; i < sizeof data; ++i) if (data[i]) return __LINE__;
    long open_call[6] = {-100, (long)"/", 0200000};
    long volume[6] = {(long)"/", (long)data};
    if (lkl_syscall(43, volume) != -5 || data[0] || lkl_syscall(43, volume) ||
        data[0] != 0x5a || data[119] != 0x5a || data[120]) return __LINE__;
    if (lkl_syscall(56, open_call) != 15) return __LINE__;
    long lock[4] = {1};
    long control[6] = {15, 3};
    if (lkl_syscall(25, control) != 0200000) return __LINE__;
    control[1] = 5;
    control[2] = (long)lock;
    if (lkl_syscall(25, control) || lock[0] != 2) return __LINE__;
    slot next[] = {4096, 4, 0, 65}, old[4] = {1};
    slot sig[] = {7, (slot)next, (slot)old, 8};
    if (guest_bus_action(lkl_syscall, validate, 4096, 8192, sig) || old[0]) return __LINE__;
    next[0] = 8192;
    if (guest_bus_action(lkl_syscall, validate, 4096, 8192, sig) != -13) return __LINE__;
    sig[1] = 0;
    if (guest_bus_action(lkl_syscall, validate, 4096, 8192, sig) || old[0] != 4096 ||
        old[1] != 4 || old[2] || old[3] != 65) return __LINE__;
    for (long nr = 172; nr <= 178; ++nr) if (lkl_syscall(nr, io) != 1) return __LINE__;
    return 0;
}

int main(void) {
    int pair[2];
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, pair)) return 1;
    signal(SIGPIPE, SIG_IGN);
    pid_t pid = fork();
    if (pid < 0) return 1;
    alarm(10);
    if (!pid) {
        close(pair[0]);
        int rc = client(pair[1]);
        if (rc) fprintf(stderr, "Root client failed at line %d\n", rc);
        _exit(rc != 0);
    }
    close(pair[1]);
    int rc = server(pair[0]);
    if (rc) fprintf(stderr, "Root server failed at line %d\n", rc);
    close(pair[0]);
    int status;
    if (waitpid(pid, &status, 0) != pid || rc || !WIFEXITED(status) || WEXITSTATUS(status)) return 1;
    puts("PASS graphical root protocol, chunking, local SIGBUS state and invalid replies");
    return 0;
}
