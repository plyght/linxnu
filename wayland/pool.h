#pragma once
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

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


#if defined(LINXNU_WESTON_CLIENT) || defined(LINXNU_QT)
static int anonymous(int fd, struct stat *st) {
    return !fstat(fd,st) && S_ISREG(st->st_mode) && !st->st_nlink && st->st_uid == geteuid();
}

static int lx_pool_request(int channel, uint32_t size, struct stat *st) {
    if (!size || size > 128u << 20) return -1;
    int flags = 0;
#ifdef MSG_NOSIGNAL
    flags = MSG_NOSIGNAL;
#endif
    size_t written = 0;
    while (written < sizeof size) {
        ssize_t n = send(channel,(unsigned char *)&size+written,sizeof size-written,flags);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return -1;
        written += n;
    }
    union {
        struct cmsghdr align;
        unsigned char bytes[CMSG_SPACE(sizeof(int))];
    } control;
    unsigned char reply;
    struct iovec iov = {&reply,1};
    struct msghdr msg = {.msg_iov=&iov,.msg_iovlen=1,.msg_control=control.bytes,
                         .msg_controllen=sizeof control.bytes};
    ssize_t n;
    do n = recvmsg(channel,&msg,0); while (n < 0 && errno == EINTR);
    int fd;
    if (n != 1 || !receive_fd(&msg,&fd) || fd < 0) return -1;

    if (reply != 'P' || fcntl(fd,F_SETFD,FD_CLOEXEC) || !anonymous(fd,st) || st->st_size != size ||
        (fcntl(fd,F_GETFL) & O_ACCMODE) != O_RDWR) goto invalid;
    return fd;
invalid:
    close(fd);
    return -1;
}
#endif
