#if defined(LINXNU_CLIENT_EGL) && defined(LINXNU_DESKTOP_COMMANDS)
#include "../macos/process.c"
#include "../macos/channel.h"
#include <assert.h>

int session_graphics;
const slot bundle_count = 2;
const unsigned char bundle_egl[] = {0, 1};

static int check_memory(slot address, slot length, int write_access) {
    return address > 0 && length != 0 && !write_access;
}

static void payload(unsigned i, char *value) {
    for (unsigned j = 0; j < 255; ++j) value[j] = (char)((i * 17 + j) % 255 + 1);
    value[1] = '=';
    value[255] = 0;
}

static int accept_state(int argc, char **argv) {
    assert(argc == 4 && !strcmp(argv[1], "--resume-client"));
    int input = desktop_channel(argv[2]), output = desktop_channel(argv[3]);
    int request, broker, services;
    int root = session_resume(input, output, check_memory, &request, &broker, &services);
    assert(root >= 3 && request >= 3 && root != request);
    assert(valid == check_memory && channel == root && getppid() == broker && services == 7);
    assert(fcntl(root, F_GETFD) == FD_CLOEXEC && fcntl(request, F_GETFD) == FD_CLOEXEC);
    assert(fcntl(input, F_GETFD) < 0 && fcntl(output, F_GETFD) < 0 && fcntl(202, F_GETFD) < 0);
    assert(terminal_session == getsid(0) && signal_mask == 0x82 && child_action.fn == 1);
    slot inherited;
    thread_exec_mask(&inherited, 0);
    assert(inherited == 32);
    int lifetime[2];
    desktop_terminal_exec(lifetime, 0);
    assert(lifetime[0] >= 3 && lifetime[1] >= 3);
    assert(files[4].fd == 9 && !files[4].local && files[5].local == BLOCKING_PIPE && !files[5].cloexec);
    assert(files[6].fd == -1 && files[255].local == EXTERNAL);
    assert(next.argc == 128 && next.envc == 384 && next.used == SESSION_BYTES && next.program == 1);
    for (unsigned i = 0; i < SESSION_ARGS; ++i) {
        char expected[256];
        payload(i, expected);
        assert(next.offsets[i] == i * 256 && !memcmp(next.data + next.offsets[i], expected, 256));
    }
    pid_t pid = getpid();
    int fds[] = {root, request, lifetime[0], lifetime[1], files[5].fd, files[255].fd, files[4].monitor - 1};
    for (unsigned i = 0; i < sizeof fds / sizeof *fds; ++i) {
        assert(fcntl(fds[i], F_GETFD) == FD_CLOEXEC);
        assert(write(fds[i], &pid, sizeof pid) == sizeof pid);
    }
    return 42;
}

static void round_trip(void) {
    int pipes[7][2];
    for (int i = 0; i < 7; ++i) {
        if (i == 2 || i == 4) assert(!pipe(pipes[i]));
        else assert(!socketpair(AF_UNIX, i == 1 ? SOCK_DGRAM : SOCK_STREAM, 0, pipes[i]));
    }
    pid_t pid = fork();
    assert(pid >= 0);
    if (!pid) {
        for (int i = 0; i < 7; ++i) {
            close(pipes[i][0]);
            assert(!fcntl(pipes[i][1], F_SETFD, FD_CLOEXEC));
        }
        assert(dup2(pipes[0][1], 202) == 202 && !fcntl(202, F_SETFD, FD_CLOEXEC));
        channel = pipes[0][1];
        int lifetime[2] = {pipes[2][1], pipes[3][1]};
        desktop_terminal_exec(lifetime, 1);
        for (int i = 0; i < SESSION_MAX; ++i) files[i].fd = -1;
        files[4] = (struct handle){9, 0, 0, pipes[6][1] + 1};
        files[5] = (struct handle){pipes[4][1], BLOCKING_PIPE, 0, 0};
        files[255] = (struct handle){pipes[5][1], EXTERNAL, 0, 0};
        terminal_session = getsid(0);
        signal_mask = 0x82;
        child_action.fn = 1;
        slot inherited = 32;
        thread_exec_mask(&inherited, 1);
        next.program = 1;
        for (unsigned i = 0; i < SESSION_ARGS; ++i) {
            char value[256];
            payload(i, value);
            assert(!pack(value, i >= 128));
        }
        assert(pack("over", 1) == -7);
        _exit(session_reexec(pipes[1][1], getppid(), 7));
    }
    for (int i = 0; i < 7; ++i) close(pipes[i][1]);
    int status;
    assert(waitpid(pid, &status, 0) == pid && WIFEXITED(status) && WEXITSTATUS(status) == 42);
    for (int i = 0; i < 7; ++i) {
        pid_t observed;
        assert(read(pipes[i][0], &observed, sizeof observed) == sizeof observed && observed == pid);
        close(pipes[i][0]);
    }
}

static void refuse(unsigned test) {
    int sockets[2];
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, sockets));
    int root[2];
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, root));
    static struct client_state bad;
    bad = (struct client_state) {.version = 2, .pid = getpid(), .root = root[0], .requests = -1,
                               .lifetime = {-1, -1}, .program = 1, .argc = 1, .data = "a"};
    for (int i = 0; i < SESSION_MAX; ++i) bad.descriptors[i].fd = -1;
    size_t n = offsetof(struct client_state, data) + 2;
    switch (test) {
    case 0: n = 4; break;
    case 1: bad.version = 1; break;
    case 2: bad.argc = UINT_MAX; break;
    case 3: bad.envc = UINT_MAX; break;
    case 4: bad.program = 0; break;
    case 5: bad.program = ULONG_MAX; break;
    case 6: bad.pid = getppid(); break;
    case 7: --n; break;
    case 8: ++n; break;
    case 9: bad.child.fn = 9; break;
    case 10: bad.lifetime[0] = root[0]; break;
    case 11: bad.descriptors[5] = (struct handle){2, EXTERNAL, 0, 0}; break;
    case 12: bad.descriptors[7] = (struct handle){4, -1, 0, 0}; break;
    case 13: bad.descriptors[7] = (struct handle){2000, 0, 0, 0}; break;
    case 14: bad.requests = root[1]; break;
    case 15: bad.terminal = -1; break;
    case 16: n = sizeof bad; break;
    case 17: assert(dup(sockets[1]) >= 0); break;
    case 18: bad.descriptors[4] = (struct handle){9, 0, 0, root[0] + 1}; break;
    case 19: bad.descriptors[4] = (struct handle){9, 0, 0, -1}; break;
    case 20: bad.descriptors[5] = (struct handle){root[1], EXTERNAL, 0, root[0] + 1}; break;
    case 21: bad.descriptors[7].monitor = root[1] + 1; break;
    default: abort();
    }
    int capacity = 2 * (int)n + 8192;
    assert(!setsockopt(sockets[0], SOL_SOCKET, SO_RCVBUF, &capacity, sizeof capacity));
    assert(!setsockopt(sockets[1], SOL_SOCKET, SO_SNDBUF, &capacity, sizeof capacity));
    assert(!fcntl(sockets[1], F_SETFL, O_NONBLOCK));
    assert(send(sockets[1], &bad, n, MSG_DONTWAIT) == (ssize_t)n);
    int request, broker, services;
    assert(session_resume(sockets[0], sockets[1], check_memory, &request, &broker, &services) == -1);
}

int main(int argc, char **argv) {
    alarm(25);
    assert(session_executable());
    if (argc > 1) return accept_state(argc, argv);
    round_trip();
    for (unsigned i = 0; i < 22; ++i) {
        pid_t child = fork();
        assert(child >= 0);
        if (!child) {
            refuse(i);
            _exit(0);
        }
        int status;
        assert(waitpid(child, &status, 0) == child && WIFEXITED(status) && !WEXITSTATUS(status));
    }
    puts("PASS self-exec preserves PID, status, 512 args and environment strings, 131072 bytes, descriptors and masks");
    puts("PASS 22 malformed client states rejected");
    return 0;
}
#endif
