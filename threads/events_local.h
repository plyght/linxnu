#include <stdio.h>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <sys/un.h>

static int accept_fd, lock_fd;
static atomic_int parked_local;

static void *blocked_local(void *context) {
    parked_local++;
    if (context) flock(lock_fd, LOCK_EX);
    else accept(accept_fd, NULL, NULL);
    _exit(118);
}

static int check_lock(void) {
    const char *path = "/tmp/wayland-1.lock";
    int first = open(path, O_RDWR | O_CREAT | O_TRUNC | O_CLOEXEC, 0660);
    if (first < 0 || flock(first, LOCK_EX | LOCK_NB)) return 80;
    struct statx a, b;
    struct stat st;
    if (statx(first, "", AT_EMPTY_PATH, STATX_ALL, &a) ||
        statx(AT_FDCWD, path, 0, STATX_ALL, &b) || !a.stx_ino || a.stx_ino != b.stx_ino ||
        !S_ISREG(a.stx_mode) || a.stx_nlink != 1 || fstat(first, &st) ||
        st.st_ino != a.stx_ino || st.st_nlink != 1) return 81;
    if (open(path, O_RDWR | O_CREAT | O_EXCL, 0600) != -1 || errno != EEXIST) return 82;
    int second = open(path, O_RDWR), alias = dup(first);
    if (second < 0 || alias < 0 || close(first) || flock(second, LOCK_SH | LOCK_NB) != -1 ||
        errno != EWOULDBLOCK || close(alias) || flock(second, LOCK_EX | LOCK_NB)) return 83;
    if (unlink(path) || statx(AT_FDCWD, path, 0, STATX_ALL, &b) != -1 || errno != ENOENT ||
        fstat(second, &st) || st.st_nlink || st.st_ino != a.stx_ino) return 84;
    first = open(path, O_RDWR | O_CREAT | O_EXCL, 0600);
    if (first < 0 || flock(first, LOCK_EX | LOCK_NB) || close(second) ||
        fstat(first, &st) || st.st_ino == a.stx_ino) return 85;
    lock_fd = open(path, O_RDWR);
    if (lock_fd < 0 || unlink(path)) return 86;
    return 0;
}

static int check_local_pair(void) {
    int fds[2];
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, fds) ||
        fcntl(fds[0], F_GETFD) != FD_CLOEXEC || fcntl(fds[1], F_GETFD) != FD_CLOEXEC) return 87;
    char byte;
    if (recv(fds[1], &byte, 1, MSG_DONTWAIT) != -1 || errno != EAGAIN ||
        send(fds[0], "a", 1, MSG_NOSIGNAL) != 1 || recv(fds[1], &byte, 1, 0) != 1 ||
        byte != 'a' || shutdown(fds[0], SHUT_WR)) return 88;
    struct pollfd wait = {fds[1], POLLIN | POLLRDHUP, 0};
    if (poll(&wait, 1, 1000) != 1 || !(wait.revents & POLLRDHUP) ||
        recv(fds[1], &byte, 1, 0) || send(fds[1], "b", 1, MSG_NOSIGNAL) != 1 ||
        recv(fds[0], &byte, 1, 0) != 1 || byte != 'b' || close(fds[0]) || close(fds[1])) return 89;
    return 0;
}

static int check_wayland_listener(void) {
    struct sockaddr_un name = {.sun_family = AF_UNIX, .sun_path = "/tmp/wayland-1"};
    struct sockaddr *addr = (struct sockaddr *)&name;
    int server = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    int client = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK, 0);
    int extra = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK, 0);
    if (server < 0 || client < 0 || extra < 0) return 90;
    struct sockaddr_un denied = {.sun_family = AF_UNIX, .sun_path = "/tmp/wayland-1/../other"};
    if (bind(server, (struct sockaddr *)&denied, sizeof denied) != -1 || errno != EACCES ||
        connect(client, (struct sockaddr *)&denied, sizeof denied) != -1 || errno != ENOENT ||
        bind(server, addr, sizeof name + 1) != -1 || errno != EINVAL ||
        socket(AF_INET, SOCK_STREAM, 0) != -1 || errno != EAFNOSUPPORT) return 91;
    if (bind(server, addr, sizeof name) || bind(client, addr, sizeof name) != -1 ||
        errno != EADDRINUSE || connect(client, addr, sizeof name) != -1 ||
        errno != ECONNREFUSED || listen(server, 1)) return 92;
    int value = 1;
    if (ioctl(server, FIONBIO, &value) || accept4(server, NULL, NULL, 0) != -1 || errno != EAGAIN ||
        connect(client, addr, sizeof name) || connect(extra, addr, sizeof name) != -1 ||
        errno != EAGAIN) return 93;
    struct sockaddr_un peer;
    socklen_t size = sizeof peer;
    int accepted = accept4(server, (struct sockaddr *)&peer, &size, SOCK_CLOEXEC | SOCK_NONBLOCK);
    if (accepted < 0 || peer.sun_family != AF_UNIX || size != 2 ||
        !(fcntl(accepted, F_GETFL) & O_NONBLOCK) || fcntl(accepted, F_GETFD) != FD_CLOEXEC) return 94;
    size = sizeof peer;
    if (getsockname(accepted, (struct sockaddr *)&peer, &size) ||
        size != strlen(name.sun_path) + 3 || strcmp(name.sun_path, peer.sun_path)) return 95;
    memset(&peer, 0, sizeof peer);
    if (getpeername(client, (struct sockaddr *)&peer, &size) || strcmp(name.sun_path, peer.sun_path) ||
        unlink(name.sun_path) || connect(extra, addr, sizeof name) != -1 || errno != ENOENT ||
        close(server) || close(extra)) return 96;
    char byte;
    if (write(client, "w", 1) != 1 || read(accepted, &byte, 1) != 1 || byte != 'w' ||
        close(client) || close(accepted)) return 97;
    return 0;
}

static int check_listener(void) {
    int rc = check_lock();
    if (!rc) rc = check_local_pair();
    if (!rc) rc = check_wayland_listener();
    if (rc) return rc;
    struct sockaddr_un name = {.sun_family = AF_UNIX};
    int length = snprintf(name.sun_path, sizeof name.sun_path, "/tmp/niri.wayland-1.%d.sock", getpid());
    int server = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0), value = 1;
    int ep = epoll_create1(EPOLL_CLOEXEC);
    struct epoll_event watch = {.events = EPOLLIN | EPOLLET, .data.u64 = 1234}, out;
    if (length <= 0 || length >= (int)sizeof name.sun_path || server < 0 ||
        bind(server, (struct sockaddr *)&name, length + 3) || listen(server, -1) ||
        ioctl(server, FIONBIO, &value) || ep < 0 || epoll_ctl(ep, EPOLL_CTL_ADD, server, &watch) ||
        epoll_wait(ep, &out, 1, 5000) != 1 || out.events != EPOLLIN ||
        out.data.u64 != watch.data.u64 || epoll_wait(ep, &out, 1, 0)) return 98;
    struct sockaddr_un addr;
    socklen_t length_out = sizeof addr;
    int fd = accept4(server, (struct sockaddr *)&addr, &length_out, SOCK_CLOEXEC);
    if (fd < 0 || length_out != 2 || addr.sun_family != AF_UNIX ||
        fcntl(fd, F_GETFL) != (O_RDWR | 0400000) ||
        fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK)) return 99;
    struct ucred cred;
    length_out = sizeof cred;
    if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &cred, &length_out) ||
        length_out != sizeof cred || cred.pid != getpid() || cred.uid || cred.gid) return 100;
    char buf[10];
    struct pollfd wait = {fd, POLLIN, 0};
    if (poll(&wait, 1, 5000) != 1 || !(wait.revents & POLLIN) ||
        recv(fd, buf, sizeof buf, 0) != sizeof buf || memcmp(buf, "\"Version\"\n", sizeof buf) ||
        recv(fd, buf, sizeof buf, 0) != -1 || errno != EAGAIN ||
        send(fd, buf, sizeof buf, MSG_NOSIGNAL) != sizeof buf ||
        fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) & ~O_NONBLOCK) || recv(fd, buf, sizeof buf, 0) ||
        close(fd) || close(ep) || unlink(name.sun_path)) return 101;
    accept_fd = server;
    value = 0;
    pthread_t blocked[2];
    if (ioctl(server, FIONBIO, &value) ||
        pthread_create(&blocked[0], NULL, blocked_local, NULL) ||
        pthread_create(&blocked[1], NULL, blocked_local, &lock_fd)) return 102;
    while (parked_local < 2) sched_yield();
    struct timespec delay = {0, 5000000};
    ppoll(NULL, 0, &delay, NULL);
    _exit(0);
}
