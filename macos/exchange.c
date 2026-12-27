#include "session.h"
#include "../wayland/server.h"
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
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

static int valid_descriptor(int fd, int wal_access) {
    if (!wal_access) return lx_unnamed_socket(fd, SOCK_STREAM);
    struct stat info;
    int flags = fcntl(fd, F_GETFL);
    int access = wal_access == 1 ? O_RDONLY : O_RDWR;
    return flags >= 0 && (flags & O_ACCMODE) == access && !fstat(fd, &info) && S_ISREG(info.st_mode) &&
           !info.st_nlink && info.st_uid == geteuid() && !(info.st_mode & 077) && info.st_size == SESSION_WAL_BYTES;
}

static ssize_t receive_rights(int fd, void *data, size_t length, int *received, int flags, int wal_access) {
    union ancillary rights = {0};
    struct iovec iov = {data, length};
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1, .msg_control = rights.bytes,
                         .msg_controllen = sizeof rights.bytes};
    ssize_t n;
#ifdef MSG_CMSG_CLOEXEC
    flags |= MSG_CMSG_CLOEXEC;
#endif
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
            if (bad || fcntl(attached, F_SETFD, FD_CLOEXEC) || !valid_descriptor(attached, wal_access)) {
                close(attached);
                bad = 1;
            } else *received = attached + 1;
        }
    }
    if (!bad) return n;
    errno = EPROTO;
    return -1;
}

ssize_t session_receive(int fd, void *data, size_t length, int *received, int flags) {
    return receive_rights(fd, data, length, received, flags, 0);
}

static long descriptor_request(int fd, struct packet *query, int *host) {
    if (session_transfer(fd, query, offsetof(struct packet, bytes), 1)) _exit(125);
    struct reply reply;
    int received = 0, wal_access = query->nr == SESSION_WAL_REGION ? (int)query->arg[2] : 0;
    for (size_t used = 0; used < sizeof reply;) {
        ssize_t n = receive_rights(fd, (unsigned char *)&reply + used, sizeof reply - used,
                                   used ? NULL : &received, 0, wal_access);
        if (n < 1) _exit(125);
        used += (size_t)n;
    }
    if (reply.size || reply.result >= (wal_access ? 1 : SESSION_MAX) || (reply.result >= 0) != !!received) _exit(125);
    *host = received - 1;
    return reply.result;
}

long session_watch(int fd, slot flags, int *monitor) {
    struct packet query = {.nr = 26, .arg = {flags, 1}};
    return descriptor_request(fd, &query, monitor);
}

long session_wal_region(int fd, slot token, slot offset, slot access, int *host) {
    if (access != 1 && access != 3) return -22;
    struct packet query = {.nr = SESSION_WAL_REGION, .arg = {token, offset, access}};
    return descriptor_request(fd, &query, host);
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
