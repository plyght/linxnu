#define LINXNU_QT 1
#include "../wayland/pool.h"
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>

static void send_descriptor(int socket, int fd, char tag) {
    union lx_pool_control control = {0};
    struct iovec io = {&tag, 1};
    struct msghdr msg = {.msg_iov = &io, .msg_iovlen = 1, .msg_control = control.bytes,
                         .msg_controllen = sizeof control.bytes};
    struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
    assert(c);
    c->cmsg_level = SOL_SOCKET;
    c->cmsg_type = SCM_RIGHTS;
    c->cmsg_len = CMSG_LEN(sizeof fd);
    memcpy(CMSG_DATA(c), &fd, sizeof fd);
    assert(sendmsg(socket, &msg, 0) == 1);
}

static void *provide(void *arg) {
    int socket = *(int *)arg;
    int fd;
    assert(lx_pool_reply(socket, 'K', &fd));
    struct stat st;
    assert(anonymous(fd, &st) && st.st_size == 16384);
    usleep(10000);
    assert(send(socket, "K", 1, 0) == 1);
    uint32_t request;
    assert(recv(socket, &request, sizeof request, MSG_WAITALL) == sizeof request);
    assert(request == (16384 | LX_FRAME_REQUEST));
    usleep(10000);
    send_descriptor(socket, fd, 'P');
    close(fd);
    return NULL;
}

static void verify(int nonblocking) {
    int pair[2];
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, pair));
    char name[] = "/tmp/linxnu-pool.XXXXXX";
    int fd = mkstemp(name);
    assert(fd >= 0 && !ftruncate(fd, 16384));
    assert(!lx_confirm_keymap(pair[0], fd));
    assert(!unlink(name));
    int alias = dup(pair[0]);
    assert(alias >= 0);
    if (nonblocking) assert(!fcntl(alias, F_SETFL, fcntl(alias, F_GETFL) | O_NONBLOCK));
    pthread_t provider;
    assert(!pthread_create(&provider, NULL, provide, &pair[1]));
    assert(lx_confirm_keymap(pair[0], fd));
    struct stat sent, received;
    int pool = lx_pool_request(pair[0], 16384 | LX_FRAME_REQUEST, &received);
    assert(pool >= 0 && !fstat(fd, &sent) && sent.st_dev == received.st_dev && sent.st_ino == received.st_ino);
    assert(fcntl(pool, F_GETFD) & FD_CLOEXEC);
    close(pool);
    assert(!pthread_join(provider, NULL));
    send_descriptor(pair[1], fd, 'K');
    assert(!lx_pool_reply(pair[0], 'K', NULL));
    assert(send(pair[1], "P", 1, 0) == 1 && !lx_pool_reply(pair[0], 'P', &pool));
    send_descriptor(pair[1], fd, 'K');
    assert(!lx_pool_reply(pair[0], 'P', &pool));
    close(pair[1]);
    assert(!lx_pool_reply(pair[0], 'K', NULL));
    close(alias);
    close(fd);
    close(pair[0]);
}

int main(void) {
    verify(0);
    verify(1);
    puts("PASS delayed keymap and buffer replies on blocking and nonblocking aliases, invalid replies refused");
    return 0;
}
