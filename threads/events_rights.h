#include <errno.h>
#include <sys/socket.h>
#include <sys/uio.h>

union rights_space {
    struct cmsghdr alignment;
    unsigned char bytes[CMSG_SPACE(sizeof(int))];
};

static int pass_fd(int socket, int fd, char marker) {
    union rights_space control = {0};
    struct iovec iov = {&marker, 1};
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1,
                         .msg_control = control.bytes, .msg_controllen = sizeof control.bytes};
    struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
    if (!c) return 0;
    c->cmsg_level = SOL_SOCKET;
    c->cmsg_type = SCM_RIGHTS;
    c->cmsg_len = CMSG_LEN(sizeof fd);
    memcpy(CMSG_DATA(c), &fd, sizeof fd);
    int flags = 0;
#ifdef MSG_NOSIGNAL
    flags = MSG_NOSIGNAL;
#endif
    return sendmsg(socket, &msg, flags) == 1;
}

static int take_fd(int socket, int *fd, char marker, int room) {
    union rights_space control = {0};
    char byte = 0;
    struct iovec iov = {&byte, 1};
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1,
                         .msg_control = control.bytes, .msg_controllen = room ? sizeof control.bytes : 0};
    int flags = 0;
#ifdef MSG_CMSG_CLOEXEC
    flags = MSG_CMSG_CLOEXEC;
#endif
    if (recvmsg(socket, &msg, flags) != 1 || byte != marker) return 0;
    struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
    if (!fd) return !c && (msg.msg_flags & MSG_CTRUNC);
    if (!c || (msg.msg_flags & MSG_CTRUNC) || c->cmsg_level != SOL_SOCKET ||
        c->cmsg_type != SCM_RIGHTS || c->cmsg_len != CMSG_LEN(sizeof *fd)) return 0;
    memcpy(fd, CMSG_DATA(c), sizeof *fd);
    return 1;
}
