#include "session.h"
#include <errno.h>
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

long session_exchange(int fd, struct packet *p, int newfd) {
    size_t length = offsetof(struct packet, bytes) + p->size;
    if (p->size > SESSION_IO) return -22;
    if (newfd >= 0) {
        union ancillary rights = {0};
        struct iovec iov = {p, length};
        struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1, .msg_control = rights.bytes,
                             .msg_controllen = sizeof rights.bytes};
        struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
        c->cmsg_level = SOL_SOCKET;
        c->cmsg_type = SCM_RIGHTS;
        c->cmsg_len = CMSG_LEN(sizeof newfd);
        memcpy(CMSG_DATA(c), &newfd, sizeof newfd);
        ssize_t n;
        do n = sendmsg(fd, &msg, 0); while (n < 0 && errno == EINTR);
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
