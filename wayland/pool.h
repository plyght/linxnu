#pragma once
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

enum { LX_FRAME_REQUEST = 1u << 31 };

static int receive_fd(struct msghdr *msg, int *fd) {
    int bad = msg->msg_flags & (MSG_TRUNC|MSG_CTRUNC);
    *fd = -1;
    for (struct cmsghdr *c = CMSG_FIRSTHDR(msg); c; c = CMSG_NXTHDR(msg,c)) {
        if (c->cmsg_level != SOL_SOCKET || c->cmsg_type != SCM_RIGHTS || c->cmsg_len < CMSG_LEN(0)) {
            bad = 1;
            continue;
        }
        size_t length = c->cmsg_len-CMSG_LEN(0);
        if (length != sizeof(int)) bad = 1;
        for (size_t pos = 0; pos+sizeof(int) <= length; pos += sizeof(int)) {
            int next;
            memcpy(&next,(unsigned char *)CMSG_DATA(c)+pos,sizeof next);
            if (*fd < 0) *fd = next;
            else {
                close(next);
                bad = 1;
            }
        }
    }
    if (bad && *fd >= 0) close(*fd);
    return !bad;
}

union lx_pool_control {
    struct cmsghdr align;
    unsigned char bytes[CMSG_SPACE(sizeof(int))];
};

static inline int64_t lx_pool_ms(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return -1;
    return (int64_t)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static inline int lx_pool_wait(int channel, short events, int64_t until) {
    struct pollfd p = {channel, events, 0};
    for (;;) {
        int64_t now = lx_pool_ms();
        if (now < 0) return 0;
        int rc = now < until ? poll(&p, 1, (int)(until - now)) : 0;
        if (rc < 0 && errno == EINTR) continue;
        if (rc < 0) return 0;
        if (rc && (p.revents & events)) return 1;
        if (rc && events == POLLIN && (p.revents & POLLHUP)) return 1;
        errno = rc ? ECONNRESET : ETIMEDOUT;
        return 0;
    }
}

static inline int lx_pool_send(int channel, void *data, size_t length, int fd) {
    struct iovec io = {data, length};
    union lx_pool_control control = {0};
    struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1};
    if (fd >= 0) {
        msg.msg_control = control.bytes;
        msg.msg_controllen = sizeof control.bytes;
        struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
        if (!c) {
            errno = EINVAL;
            return 0;
        }
        c->cmsg_level = SOL_SOCKET;
        c->cmsg_type = SCM_RIGHTS;
        c->cmsg_len = CMSG_LEN(sizeof fd);
        memcpy(CMSG_DATA(c), &fd, sizeof fd);
    }
    int flags = MSG_DONTWAIT;
#ifdef MSG_NOSIGNAL
    flags |= MSG_NOSIGNAL;
#endif
    int64_t until = lx_pool_ms() + 10000;
    while (io.iov_len) {
        ssize_t n = sendmsg(channel, &msg, flags);
        if (n < 0) {
            if (errno != EINTR && errno != EAGAIN && errno != EWOULDBLOCK) return 0;
            if (!lx_pool_wait(channel, POLLOUT, until)) return 0;
            continue;
        }
        if (!n) {
            errno = EPIPE;
            return 0;
        }
        io.iov_len -= (size_t)n;
        io.iov_base = (unsigned char *)io.iov_base + n;
        msg.msg_control = NULL;
        msg.msg_controllen = 0;
    }
    return 1;
}

static inline int lx_pool_tag(int channel, unsigned char tag, int fd) {
    return lx_pool_send(channel, &tag, 1, fd);
}

static inline int lx_pool_reply(int channel, unsigned char tag, int *fd) {
    int64_t until = lx_pool_ms() + 10000;
    union lx_pool_control control = {0};
    unsigned char reply;
    struct iovec io = {&reply, 1};
    struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1, .msg_control = control.bytes,
                         .msg_controllen = sizeof control.bytes};
    ssize_t n;
    for (;;) {
        msg.msg_controllen = sizeof control.bytes;
        msg.msg_flags = 0;
        n = recvmsg(channel, &msg, MSG_DONTWAIT);
        if (n >= 0) break;
        if (errno != EINTR && errno != EAGAIN && errno != EWOULDBLOCK) return 0;
        if (!lx_pool_wait(channel, POLLIN, until)) return 0;
    }
    int delivered;
    if (!receive_fd(&msg, &delivered)) {
        errno = EPROTO;
        return 0;
    }
    if (n != 1 || reply != tag || (fd != NULL) != (delivered >= 0)) {
        if (delivered >= 0) close(delivered);
        errno = n ? EPROTO : ECONNRESET;
        return 0;
    }
    if (fd) *fd = delivered;
    return 1;
}

#if defined(LINXNU_WESTON_CLIENT) || defined(LINXNU_QT) || defined(LINXNU_DESKTOP_COMMANDS)
static int anonymous(int fd, struct stat *st) {
    return !fstat(fd,st) && S_ISREG(st->st_mode) && !st->st_nlink && st->st_uid == geteuid();
}

static int lx_confirm_keymap(int channel, int fd) {
    struct stat st;
    if (channel < 0 || !anonymous(fd, &st) || st.st_size <= 0 || st.st_size > (1 << 20)) {
        errno = EPROTO;
        return 0;
    }
    return lx_pool_tag(channel, 'K', fd) && lx_pool_reply(channel, 'K', NULL);
}

static int lx_pool_request(int channel, uint32_t request, struct stat *st) {
    uint32_t size = request & ~LX_FRAME_REQUEST;
    if (channel < 0 || !size || size > 128u << 20) return -1;
    if (!lx_pool_send(channel, &request, sizeof request, -1)) return -1;
    int fd;
    if (!lx_pool_reply(channel, 'P', &fd)) return -1;

    if (fcntl(fd,F_SETFD,FD_CLOEXEC) || !anonymous(fd,st) || st->st_size != size ||
        (fcntl(fd,F_GETFL) & O_ACCMODE) != O_RDWR) goto invalid;
    return fd;
invalid:
    close(fd);
    errno = EPROTO;
    return -1;
}
#endif
