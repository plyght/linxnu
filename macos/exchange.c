#include "session.h"
#include "../wayland/server.h"
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

int session_transfer(int fd, void *p, size_t n, int writing) {
    unsigned char *cursor = p;
    while (n) {
        ssize_t bytes = writing ? write(fd, cursor, n) : read(fd, cursor, n);
        if (bytes < 0 && errno == EINTR) continue;
        if (bytes <= 0) return -1;
        cursor += bytes;
        n -= bytes;
    }
    return 0;
}

ssize_t session_send(int fd, void *data, size_t length, int newfd, int flags) {
    union ancillary rights = {0};
    struct iovec iov = {data, length};
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1};
    if (newfd >= 0) {
        msg.msg_control = rights.bytes;
        msg.msg_controllen = sizeof rights.bytes;
        struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
        c->cmsg_level = SOL_SOCKET;
        c->cmsg_type = SCM_RIGHTS;
        c->cmsg_len = CMSG_LEN(sizeof newfd);
        memcpy(CMSG_DATA(c), &newfd, sizeof newfd);
    }
    ssize_t n;
    do n = sendmsg(fd, &msg, flags); while (n < 0 && errno == EINTR);
    return n;
}

ssize_t session_receive(int fd, void *data, size_t length, int *received, int flags) {
    union ancillary rights = {0};
    struct iovec iov = {data, length};
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1, .msg_control = rights.bytes,
                         .msg_controllen = sizeof rights.bytes};
    ssize_t n;
    do n = recvmsg(fd, &msg, flags); while (n < 0 && errno == EINTR);
    if (n <= 0) return n;
    int bad = msg.msg_flags & (MSG_CTRUNC | MSG_TRUNC);
    for (struct cmsghdr *c = CMSG_FIRSTHDR(&msg); c; c = CMSG_NXTHDR(&msg, c)) {
        if (c->cmsg_level != SOL_SOCKET || c->cmsg_type != SCM_RIGHTS || c->cmsg_len < CMSG_LEN(0)) {
            bad = 1;
            continue;
        }
        size_t bytes = c->cmsg_len - CMSG_LEN(0);
        if (bytes != sizeof(int) || !received || *received) bad = 1;
        for (size_t i = 0; i + sizeof(int) <= bytes; i += sizeof(int)) {
            int attached;
            memcpy(&attached, (unsigned char *)CMSG_DATA(c) + i, sizeof attached);
            if (bad || !lx_unnamed_socket(attached, SOCK_STREAM) || fcntl(attached, F_SETFD, FD_CLOEXEC)) {
                close(attached);
                bad = 1;
            } else *received = attached + 1;
        }
    }
    if (!bad) return n;
    errno = EPROTO;
    return -1;
}

long session_watch(int fd, slot flags, int *monitor) {
    struct packet query = {.nr = 26, .arg = {flags, 1}};
    if (session_transfer(fd, &query, offsetof(struct packet, bytes), 1)) _exit(125);
    struct reply reply;
    int received = 0;
    ssize_t n = session_receive(fd, &reply, sizeof reply, &received, 0);
    if (n < 1 || session_transfer(fd, (unsigned char *)&reply + n, sizeof reply - n, 0) ||
        reply.size || reply.result >= SESSION_MAX || (reply.result >= 0) != !!received) _exit(125);
    *monitor = received - 1;
    return reply.result;
}

long session_exchange(int fd, struct packet *p, int newfd) {
    size_t length = offsetof(struct packet, bytes) + p->size;
    if (p->size > SESSION_IO) return -22;
    if (newfd >= 0) {
        ssize_t n = session_send(fd, p, length, newfd, 0);
        if (n < 1 || session_transfer(fd, (unsigned char *)p + n, length - n, 1)) _exit(125);
    } else if (session_transfer(fd, p, length, 1)) _exit(125);
    struct reply reply;
    if (session_transfer(fd, &reply, sizeof reply, 0) || reply.size > SESSION_IO ||
        session_transfer(fd, p->bytes, reply.size, 0)) _exit(125);
    p->size = reply.size;
    return reply.result;
}

int session_profile(int fd, long uid, struct session_profile *profile) {
    if (fd < 0 || uid < 1000 || uid > 60000) return -1;
    struct packet query = {.nr = SESSION_ACCOUNT, .arg = {(slot)uid}};
    if (session_exchange(fd, &query, -1) || !query.size || query.size > SESSION_NAME + 1 ||
        query.bytes[query.size - 1] || strlen((char *)query.bytes) + 1 != query.size) return -1;
    const char *name = (char *)query.bytes;
    if (!session_name(name) || !strcmp(name, "root")) return -1;
    snprintf(profile->home, sizeof profile->home, "HOME=/home/%.*s", SESSION_NAME, name);
    snprintf(profile->user, sizeof profile->user, "USER=%.*s", SESSION_NAME, name);
    snprintf(profile->login, sizeof profile->login, "LOGNAME=%.*s", SESSION_NAME, name);
    snprintf(profile->runtime, sizeof profile->runtime, "XDG_RUNTIME_DIR=/run/user/%ld", uid);
    return 0;
}
