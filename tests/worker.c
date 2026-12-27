#if defined(LINXNU_SPAWN)
#include "../macos/session.h"
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/wait.h>
#include <unistd.h>

static int child(int control) {
    int map[3];
    assert(session_worker_parent(control));
    assert(read(control, map, sizeof map) == sizeof map);
    assert(map[0] != map[1] && map[0] != control && map[1] != control);
    assert(fcntl(map[2], F_GETFD) < 0 && errno == EBADF);
    char in[5];
    assert(read(map[0], in, sizeof in) == sizeof in && !memcmp(in, "ready", sizeof in));
    assert(write(map[1], "child", sizeof in) == sizeof in);
    assert(!session_worker_send(control, "ok", 2));
    return 42;
}

int main(int argc, char **argv) {
    if (argc == 3 && !strcmp(argv[1], "--spawn-client")) return child(atoi(argv[2]));
    assert(argc == 1);
    int input[2], output[2], pair[2];
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, pair));
    assert(!session_worker_parent(pair[1]));
    close(pair[0]);
    close(pair[1]);
    assert(!pipe(input) && !pipe(output));
    int extra = fcntl(input[0], F_DUPFD, 64);
    int map[] = {fcntl(input[0], F_DUPFD_CLOEXEC, 32), output[1], extra};
    assert(extra >= 64 && map[0] >= 32 && !fcntl(output[1], F_SETFD, FD_CLOEXEC));
    int copy = map[0];
    int *sources[3] = {map, map + 1};
    int control;
    long pid = session_worker(argv[0], sources, 2, -1, &control);
    assert(pid > 0 && control >= 3);
    assert(!session_worker_send(control, map, sizeof map));
    assert(write(input[1], "ready", 5) == 5);
    close(input[0]);
    close(input[1]);
    close(output[1]);
    close(copy);
    close(extra);
    char reply[5];
    assert(recv(control, reply, 2, MSG_WAITALL) == 2 && !memcmp(reply, "ok", 2));
    int status;
    assert(waitpid((pid_t)pid, &status, 0) == pid && WIFEXITED(status) && WEXITSTATUS(status) == 42);
    assert(read(output[0], reply, sizeof reply) == sizeof reply && !memcmp(reply, "child", sizeof reply));
    assert(!read(output[0], reply, sizeof reply));
    close(output[0]);
    close(control);
    puts("PASS native worker handoff, private pipes, parent identity and exclusion of unrelated descriptors");
    return 0;
}
#endif
