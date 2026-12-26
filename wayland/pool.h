#pragma once
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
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


#if defined(LINXNU_WESTON_CLIENT) || defined(LINXNU_QT) || defined(LINXNU_DESKTOP_COMMANDS)
static int anonymous(int fd, struct stat *st) {
    return !fstat(fd,st) && S_ISREG(st->st_mode) && !st->st_nlink && st->st_uid == geteuid();
}

union lx_pool_control {
    struct cmsghdr align;
    unsigned char bytes[CMSG_SPACE(sizeof(int))];
};

static int lx_pool_wait(int channel, short events) {
    struct pollfd p = {channel, events, 0};
    int rc;
    do rc = poll(&p, 1, 10000); while (rc < 0 && errno == EINTR);
    return rc == 1 && (p.revents & events);
}

static int lx_pool_reply(int channel, unsigned char tag, int *fd) {
    if (!lx_pool_wait(channel, POLLIN)) return 0;
    union lx_pool_control control = {0};
    unsigned char reply;
    struct iovec io = {&reply, 1};
    struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1, .msg_control = control.bytes,
                         .msg_controllen = sizeof control.bytes};
    ssize_t n;
    do n = recvmsg(channel, &msg, MSG_DONTWAIT); while (n < 0 && errno == EINTR);
    int delivered;
    if (n < 0 || !receive_fd(&msg, &delivered)) return 0;
    if (n != 1 || reply != tag || (fd != NULL) != (delivered >= 0)) {
        if (delivered >= 0) close(delivered);
        return 0;
    }
    if (fd) *fd = delivered;
    return 1;
}

static int lx_confirm_keymap(int channel, int fd) {
    struct stat st;
    if (channel < 0 || !anonymous(fd, &st) || st.st_size <= 0 || st.st_size > (1 << 20)) return 0;
    unsigned char tag = 'K';
    struct iovec io = {&tag, 1};
    union lx_pool_control control = {0};
    struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1, .msg_control = control.bytes,
                         .msg_controllen = sizeof control.bytes};
    struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
    if (!c) return 0;
    c->cmsg_level = SOL_SOCKET;
    c->cmsg_type = SCM_RIGHTS;
    c->cmsg_len = CMSG_LEN(sizeof fd);
    memcpy(CMSG_DATA(c), &fd, sizeof fd);
    if (!lx_pool_wait(channel, POLLOUT)) return 0;
    int flags = MSG_DONTWAIT;
#ifdef MSG_NOSIGNAL
    flags |= MSG_NOSIGNAL;
#endif
    ssize_t n;
    do n = sendmsg(channel, &msg, flags); while (n < 0 && errno == EINTR);
    return n == 1 && lx_pool_reply(channel, 'K', NULL);
}

static int lx_pool_request(int channel, uint32_t request, struct stat *st) {
    uint32_t size = request & ~LX_FRAME_REQUEST;
    if (channel < 0 || !size || size > 128u << 20) return -1;
    int flags = MSG_DONTWAIT;
#ifdef MSG_NOSIGNAL
    flags |= MSG_NOSIGNAL;
#endif
    size_t written = 0;
    while (written < sizeof request) {
        if (!lx_pool_wait(channel, POLLOUT)) return -1;
        ssize_t n = send(channel,(unsigned char *)&request+written,sizeof request-written,flags);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return -1;
        written += n;
    }
    int fd;
    if (!lx_pool_reply(channel, 'P', &fd)) return -1;

    if (fcntl(fd,F_SETFD,FD_CLOEXEC) || !anonymous(fd,st) || st->st_size != size ||
        (fcntl(fd,F_GETFL) & O_ACCMODE) != O_RDWR) goto invalid;
    return fd;
invalid:
    close(fd);
    return -1;
}
#endif
