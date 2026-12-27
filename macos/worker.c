#if defined(__linux__) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif
#include "session.h"
#include "../wayland/server.h"
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <sys/time.h>
#include <unistd.h>

static int deadline(int fd) {
#ifdef SO_NOSIGPIPE
    int on = 1;
    if (setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on)) return 0;
#endif
    struct timeval limit = {.tv_sec = 10};
    return !setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit) &&
           !setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &limit, sizeof limit);
}

int session_worker_send(int fd, const void *data, size_t size) {
    const unsigned char *p = data;
    int flags = 0;
#ifdef MSG_NOSIGNAL
    flags = MSG_NOSIGNAL;
#endif
    while (size) {
        ssize_t n = send(fd, p, size, flags);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return -1;
        size -= (size_t)n;
        p += n;
    }
    return 0;
}

int session_worker_parent(int fd) {
    if (fd < 3 || getppid() <= 1 || !lx_unnamed_socket(fd, SOCK_STREAM) || !deadline(fd)) return 0;
#ifdef __APPLE__
    pid_t pid = 0;
    socklen_t size = sizeof pid;
    uid_t uid;
    gid_t gid;
    return !getsockopt(fd, SOL_LOCAL, LOCAL_PEERPID, &pid, &size) && size == sizeof pid &&
           pid == getppid() && !getpeereid(fd, &uid, &gid) && uid == getuid();
#else
    struct ucred peer;
    socklen_t size = sizeof peer;
    return !getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &peer, &size) && size == sizeof peer &&
           peer.pid == getppid() && peer.uid == getuid();
#endif
}

static int remap(posix_spawn_file_actions_t *actions, int **sources, int count) {
    for (int i = 0; i < count; ++i) {
        int first = i;
        for (int k = i + 1; k < count; ++k)
            if (*sources[k] < *sources[first]) first = k;
        int *p = sources[first];
        sources[first] = sources[i];
        sources[i] = p;
        if (*p < 3 + i || (i && *sources[i - 1] == *p)) return EINVAL;
    }
#ifdef __APPLE__
    for (int i = 0; i < 3; ++i) {
        int rc = posix_spawn_file_actions_addinherit_np(actions, i);
        if (rc) return rc;
    }
#endif
    for (int i = 0; i < count; ++i) {
        int target = i + 3;
        int *p = sources[i];
#ifdef __APPLE__
        int rc = target == *p ? posix_spawn_file_actions_addinherit_np(actions, target) :
                                posix_spawn_file_actions_adddup2(actions, *p, target);
#else
        int rc = posix_spawn_file_actions_adddup2(actions, *p, target);
#endif
        if (rc) return rc;
        *p = target;
    }
#ifdef __APPLE__
    return 0;
#else
    return posix_spawn_file_actions_addclosefrom_np(actions, count + 3);
#endif
}

long session_worker(const char *program, int **sources, int count, int pgroup, int *control) {
    int pair[2];
    if (count < 1 || count > SESSION_MAX + 4 || socketpair(AF_UNIX, SOCK_STREAM, 0, pair)) return -24;
    int socket = pair[1];
    sources[count++] = &socket;
    posix_spawn_file_actions_t actions;
    posix_spawnattr_t attributes;
    int rc = posix_spawn_file_actions_init(&actions);
    int have_actions = !rc;
    if (!rc) rc = posix_spawnattr_init(&attributes);
    int have_attributes = !rc;
    if (!rc && !deadline(pair[0])) rc = EIO;
    if (!rc) rc = remap(&actions, sources, count);
    short flags = pgroup >= 0 ? POSIX_SPAWN_SETPGROUP : 0;
#ifdef __APPLE__
    flags |= POSIX_SPAWN_CLOEXEC_DEFAULT;
#endif
    if (!rc && pgroup >= 0) rc = posix_spawnattr_setpgroup(&attributes, pgroup);
    if (!rc) rc = posix_spawnattr_setflags(&attributes, flags);
    char number[16];
    snprintf(number, sizeof number, "%d", socket);
    char *args[] = {(char *)program, "--spawn-client", number, NULL};
    char *env[] = {"PATH=/usr/bin:/bin", NULL};
    pid_t pid = 0;
    if (!rc) rc = posix_spawn(&pid, program, &actions, &attributes, args, env);
    if (have_actions) posix_spawn_file_actions_destroy(&actions);
    if (have_attributes) posix_spawnattr_destroy(&attributes);
    close(pair[1]);
    if (rc) {
        close(pair[0]);
        return rc == EAGAIN ? -11 : rc == ENOMEM ? -12 : rc == EMFILE ? -24 : rc == EPERM ? -1 : -5;
    }
    *control = pair[0];
    return pid;
}
