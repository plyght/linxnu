#pragma once
#include "../wayland/server.h"
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static inline int desktop_socket(const char *name, int type) {
    char *end;
    if (!name || !*name || name[strspn(name, "0123456789")]) return -1;
    long n = strtol(name, &end, 10);
    if (*end || n < 3 || n > INT_MAX || !lx_unnamed_socket((int)n, type)) return -1;
    if (fcntl((int)n, F_SETFD, FD_CLOEXEC)) return -1;
#ifdef SO_NOSIGPIPE
    int on = 1;
    if (setsockopt((int)n, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on)) return -1;
#endif
    return (int)n;
}

static inline int desktop_channel(const char *name) {
    return desktop_socket(name, SOCK_STREAM);
}

static inline int desktop_rights(int socket, void *record, size_t length, int first, int second) {
    int files[] = {first, second};
    size_t size = second < 0 ? sizeof *files : sizeof files;
    union { struct cmsghdr align; unsigned char bytes[CMSG_SPACE(sizeof files)]; } data = {0};
    struct iovec io = {record, length};
    struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1, .msg_control = data.bytes,
                         .msg_controllen = CMSG_SPACE(size)};
    struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
    if (!c) return 0;
    c->cmsg_level = SOL_SOCKET;
    c->cmsg_type = SCM_RIGHTS;
    c->cmsg_len = CMSG_LEN(size);
    memcpy(CMSG_DATA(c), files, size);
    int flags = MSG_DONTWAIT;
#ifdef MSG_NOSIGNAL
    flags |= MSG_NOSIGNAL;
#endif
    ssize_t n;
    do n = sendmsg(socket, &msg, flags); while (n < 0 && errno == EINTR);
    return n > 0 && (size_t)n == length;
}

static inline int desktop_share(int socket, char tag, int first, int second) {
    return desktop_rights(socket, &tag, 1, first, second);
}
