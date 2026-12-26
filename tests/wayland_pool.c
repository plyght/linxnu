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
    assert(lx_pool_tag(socket, 'K', -1));
    uint32_t request;
    assert(recv(socket, &request, sizeof request, MSG_WAITALL) == sizeof request);
    assert(request == (16384 | LX_FRAME_REQUEST));
    usleep(10000);
    assert(lx_pool_tag(socket, 'P', fd));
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

struct blocked {
    int socket;
    size_t bytes;
};

static void *drain(void *arg) {
    struct blocked *state = arg;
    usleep(20000);
    for (size_t left = state->bytes; left;) {
        unsigned char bytes[1024];
        ssize_t n = recv(state->socket, bytes, left < sizeof bytes ? left : sizeof bytes, 0);
        assert(n > 0);
        left -= (size_t)n;
    }
    assert(lx_pool_reply(state->socket, 'K', NULL));
    return NULL;
}

static void verify_backpressure(void) {
    int pair[2], size = 16384;
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, pair));
    assert(!setsockopt(pair[0], SOL_SOCKET, SO_SNDBUF, &size, sizeof size));
    int alias = dup(pair[0]);
    assert(alias >= 0 && !fcntl(alias, F_SETFL, fcntl(alias, F_GETFL) | O_NONBLOCK));
    unsigned char bytes[1024] = {0};
    struct blocked state = {pair[1], 0};
    for (;;) {
        ssize_t n = send(pair[0], bytes, sizeof bytes, MSG_DONTWAIT);
        if (n < 0) break;
        assert(n && state.bytes < 1048576);
        state.bytes += (size_t)n;
    }
    assert(state.bytes && (errno == EAGAIN || errno == EWOULDBLOCK));
    pthread_t reader;
    assert(!pthread_create(&reader, NULL, drain, &state));
    assert(lx_pool_tag(pair[0], 'K', -1));
    assert(!pthread_join(reader, NULL));
    close(alias);
    close(pair[0]);
    close(pair[1]);
}

static void verify_relay(void) {
    int pair[2], links[2], peer, allocator;
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, pair));
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, links));
    send_descriptor(pair[1], links[0], 'W');
    send_descriptor(pair[1], links[1], 'A');
    assert(lx_pool_reply(pair[0], 'W', &peer));
    assert(lx_pool_reply(pair[0], 'A', &allocator));
    assert(lx_pool_tag(pair[0], 'R', -1));
    assert(lx_pool_reply(pair[1], 'R', NULL));
    close(links[0]);
    close(links[1]);
    close(pair[1]);
    assert(!lx_pool_reply(pair[0], 'K', NULL) && errno == ECONNRESET);
    assert(lx_pool_tag(allocator, 'K', -1));
    assert(!shutdown(allocator, SHUT_WR));
    assert(lx_pool_reply(peer, 'K', NULL));
    assert(!lx_pool_reply(peer, 'K', NULL) && errno == ECONNRESET);
    close(allocator);
    close(peer);
    close(pair[0]);
}

int main(void) {
    verify(0);
    verify(1);
    verify_backpressure();
    for (int i = 0; i < 32; ++i) verify_relay();
    puts("PASS keymap acknowledgement under backpressure and 32 confirmed descriptor handoffs");
    puts("PASS delayed keymap and buffer replies on blocking and nonblocking aliases, invalid replies refused");
    return 0;
}
