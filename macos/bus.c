#include "events.h"
#include "port.h"
#include "../wayland/pool.h"
#include "../wayland/server.h"
#include <pthread.h>
#include <stdio.h>

static pthread_t control_thread;
static int control;
static unsigned long termination[4];
extern const char code_begin[] __asm__("_app_code_begin");
extern const char code_end[] __asm__("_app_code_end");

long bus_action(const unsigned long *r, thread_range valid) {
    if (r[3] != 8) return -22;
    unsigned long next[4];
    if (r[1]) {
        if (!valid(r[1], sizeof next, 0)) return -14;
        memcpy(next, (const void *)r[1], sizeof next);
        if ((next[1] & ~0x14000000ul) || next[0] < (unsigned long)code_begin ||
            next[0] > (unsigned long)code_end - 4 || (next[0] & 3)) return -22;
    }
    if (r[2]) {
        if (!valid(r[2], sizeof termination, 1)) return -14;
        memcpy((void *)r[2], termination, sizeof termination);
    }
    if (r[1]) memcpy(termination, next, sizeof termination);
    return 0;
}

long bus_interrupt(void) {
    return thread_interrupt_handler(15, termination[0]);
}

static int supply(syscall_fn call, const char *path, const char *content, int mode) {
    long args[6] = {-100, (long)path, 0301, mode};
    long fd = call(56, args);
    if (fd < 0) return -1;
    long size = (long)strlen(content);
    long data[6] = {fd, (long)content, size};
    long count = call(64, data);
    return call(57, data) || count != size;
}

int bus_files(syscall_fn call, int uid, int gid) {
    long devices[6] = {-100, (long)"/dev", 0755};
    long etc[6] = {-100, (long)"/etc", 0755};
    long null[6] = {-100, (long)"/dev/null", uid ? 020600 : 020666, 0x103};
    long rc = call(34, devices);
    if (rc && rc != -17) return -1;
    rc = call(33, null);
    if (rc && rc != -17) return -1;
    long owner[6] = {-100, (long)"/dev/null", uid, gid};
    if (uid && call(54, owner)) return -1;
    char passwd[160] = "root:x:0:0::/root:/usr/bin/bash\n";
    char group[96] = "root:x:0:\n";
    if (uid) {
        size_t first = strlen(passwd), second = strlen(group);
        int n = snprintf(passwd + first, sizeof passwd - first, "linxnu:x:%d:%d::/:/usr/bin/bash\n", uid, gid);
        int m = snprintf(group + second, sizeof group - second, "linxnu:x:%d:\n", gid);
        if (n < 0 || m < 0 || (size_t)n >= sizeof passwd - first || (size_t)m >= sizeof group - second) return -1;
    }
    int mode = uid ? 0444 : 0600;
    return call(34, etc) || supply(call, "/etc/passwd", passwd, mode) ||
           supply(call, "/etc/group", group, mode) ||
           supply(call, "/etc/nsswitch.conf", "passwd: files\ngroup: files\n", mode);
}

int bus_owner(syscall_fn call, int uid, int gid) {
    long empty[6] = {0}, groups[6] = {gid, gid}, users[6] = {uid, uid};
    if (!uid && !gid) return call(147, users) || call(149, groups);
    return uid < 1 || gid < 1 || call(159, empty) || call(149, groups) || call(147, users) || call(158, empty);
}

static void *connections(void *arg) {
    (void)arg;
    for (;;) {
        int32_t pid;
        union { struct cmsghdr align; unsigned char bytes[CMSG_SPACE(sizeof(int))]; } data = {0};
        struct iovec io = {&pid, sizeof pid};
        struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1, .msg_control = data.bytes,
                             .msg_controllen = sizeof data.bytes};
        ssize_t n;
        do n = recvmsg(control, &msg, MSG_WAITALL); while (n < 0 && errno == EINTR);
        if (n <= 0) break;
        int client;
        if (!receive_fd(&msg, &client) || client < 0) break;
        if (n != sizeof pid || pid <= 0 || !lx_unnamed_socket(client, SOCK_STREAM) ||
            !desktop_bus_accept(client, pid)) {
            close(client);
            break;
        }
        int flags = 0;
#ifdef MSG_NOSIGNAL
        flags = MSG_NOSIGNAL;
#endif
        do n = send(control, "D", 1, flags); while (n < 0 && errno == EINTR);
        if (n != 1) break;
    }
    shutdown(control, SHUT_RDWR);
    desktop_events_signal(15);
    return NULL;
}

int bus_start(int fd) {
    control = fd;
    return pthread_create(&control_thread, NULL, connections, NULL) == 0;
}

void bus_stop(void) {
    shutdown(control, SHUT_RDWR);
    pthread_join(control_thread, NULL);
    close(control);
}
