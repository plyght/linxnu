#if defined(__linux__) && defined(LINXNU_WINIT)
#include "../macos/events.h"
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

typedef unsigned long word;
enum { P = 16384, BYTES = 488 * 704 * 4, SPAN = (BYTES + P - 1) & ~(P - 1) };
union packet { struct cmsghdr alignment; unsigned char data[CMSG_SPACE(sizeof(int))]; };
static struct {
    struct sockaddr_un name;
    struct msghdr msg;
    struct iovec vec;
    char indicator;
    union packet control;
} io;

static int valid(word ptr, word length, int write) {
    (void)write;
    return ptr >= (word)&io && length <= sizeof io && ptr - (word)&io <= sizeof io - length;
}

static long invoke(const word *r) {
    long result = 0;
    assert(desktop_events_call(r, valid, &result));
    return result;
}

#define CALL(nr, ...) invoke((word[9]){__VA_ARGS__, [8] = (nr)})

static int deliver(int peer, int receiver, int fd) {
    char marker = 'P';
    union packet data = {0};
    struct iovec vec = {&marker, 1};
    struct msghdr message = {.msg_iov = &vec, .msg_iovlen = 1,
                             .msg_control = data.data, .msg_controllen = sizeof data};
    struct cmsghdr *c = CMSG_FIRSTHDR(&message);
    c->cmsg_level = SOL_SOCKET;
    c->cmsg_type = SCM_RIGHTS;
    c->cmsg_len = CMSG_LEN(sizeof fd);
    memcpy(CMSG_DATA(c), &fd, sizeof fd);
    assert(sendmsg(peer, &message, 0) == 1);
    io.vec = (struct iovec){&io.indicator, 1};
    io.msg = (struct msghdr){.msg_iov = &io.vec, .msg_iovlen = 1,
                             .msg_control = io.control.data, .msg_controllen = sizeof io.control};
    assert(CALL(212, receiver, (word)&io.msg, MSG_DONTWAIT) == 1 && io.indicator == marker);
    c = CMSG_FIRSTHDR(&io.msg);
    if (!c) {
        assert(io.msg.msg_flags == MSG_CTRUNC);
        return -1;
    }
    assert(!io.msg.msg_flags && c->cmsg_level == SOL_SOCKET && c->cmsg_type == SCM_RIGHTS);
    assert(c->cmsg_len == CMSG_LEN(sizeof fd));
    memcpy(&fd, CMSG_DATA(c), sizeof fd);
    return fd;
}

static void selection(int first, int receiver, int second, int other) {
    int ends[2];
    assert(!pipe(ends));
    assert(deliver(first, receiver, ends[1]) == -1);
    assert(!fcntl(ends[0], F_SETFL, O_NONBLOCK) && !fcntl(ends[1], F_SETFL, O_NONBLOCK));
    assert(deliver(first, receiver, ends[0]) == -1);
    assert(deliver(first, receiver, second) == -1);
    int writer = deliver(first, receiver, ends[1]);
    assert(writer >= 0 && !close(ends[1]));
    assert(CALL(63, writer, (word)&io.indicator, 1) == -9);
    assert(CALL(64, writer, (word)&io.indicator, 1) == 1);
    char value;
    assert(read(ends[0], &value, 1) == 1 && value == 'P');
    assert(CALL(211, other, (word)&io.msg, MSG_DONTWAIT) == 1);
    assert(recvmsg(second, &io.msg, MSG_DONTWAIT) == 1 && !io.msg.msg_flags);
    struct cmsghdr *c = CMSG_FIRSTHDR(&io.msg);
    assert(c && c->cmsg_level == SOL_SOCKET && c->cmsg_type == SCM_RIGHTS && c->cmsg_len == CMSG_LEN(sizeof(int)));
    int forwarded;
    memcpy(&forwarded, CMSG_DATA(c), sizeof forwarded);
    assert(write(forwarded, "T", 1) == 1 && !close(forwarded));
    assert(read(ends[0], &value, 1) == 1 && value == 'T');
    assert(!close(ends[0]));
    assert(CALL(64, writer, (word)&io.indicator, 1) == -32 && !CALL(57, writer));
    assert(!pipe(ends) && !fcntl(ends[1], F_SETFL, O_NONBLOCK));
    writer = deliver(first, receiver, ends[1]);
    assert(writer >= 0 && !close(ends[1]) && !CALL(57, writer));
    assert(!read(ends[0], &value, 1) && !close(ends[0]));
}

struct pending {
    const unsigned char *bytes;
    int reader, checks, value;
};

static int read_finished(void *context) {
    struct pending *task = context;
    char byte;
    assert(recv(task->reader, &byte, 1, MSG_DONTWAIT) == -1 && errno == EAGAIN);
    ++task->checks;
    return task->bytes[0] == task->value && task->bytes[BYTES - 1] == task->value;
}

static void ordered(struct desktop_pixels view, int peer, int receiver, int second, int other) {
    struct pending task = {view.alias, peer, 0, 43};
    io.indicator = 'r';
    io.vec = (struct iovec){&io.indicator, 1};
    io.msg = (struct msghdr){.msg_iov = &io.vec, .msg_iovlen = 1};
    assert(!desktop_wayland_defer(0, &task, read_finished));
    assert(desktop_wayland_defer(view.peer, &task, read_finished));
    assert(!desktop_wayland_defer(view.peer, &task, read_finished));
    char value;
    assert(CALL(64, other, (word)&io.indicator, 1) == 1 && !task.checks);
    assert(recv(second, &value, 1, MSG_DONTWAIT) == 1 && value == 'r');
    assert(CALL(64, receiver, (word)&io.indicator, 1) == 1 && task.checks == 1);
    assert(recv(peer, &value, 1, MSG_DONTWAIT) == 1 && value == 'r');
    assert(desktop_wayland_defer(view.peer, &task, read_finished));
    assert(CALL(211, receiver, (word)&io.msg) == 1 && task.checks == 2);
    assert(recv(peer, &value, 1, MSG_DONTWAIT) == 1 && value == 'r');
    ++task.value;
    assert(desktop_wayland_defer(view.peer, &task, read_finished));
    assert(CALL(211, receiver, (word)&io.msg) == -5 && task.checks == 3);
    assert(CALL(64, receiver, (word)&io.indicator, 1) == -5 && task.checks == 3);
    assert(recv(peer, &value, 1, MSG_DONTWAIT) == -1 && errno == EAGAIN);
    assert(CALL(211, other, (word)&io.msg) == 1 && task.checks == 3);
    assert(recv(second, &value, 1, MSG_DONTWAIT) == 1 && value == 'r');
    assert(!desktop_wayland_complete(0));
}

int main(void) {
    assert(desktop_events_start());
    int server = CALL(198, AF_UNIX, SOCK_STREAM);
    io.name = (struct sockaddr_un){.sun_family = AF_UNIX, .sun_path = "/tmp/wayland-43"};
    assert(server >= 0 && !CALL(200, server, (word)&io.name, sizeof io.name));
    assert(!CALL(201, server, 2));
    int first = desktop_listener_connect(DESKTOP_WAYLAND, 0);
    int second = desktop_listener_connect(DESKTOP_WAYLAND, 0);
    int receiver = CALL(202, server), other = CALL(202, server);
    assert(first >= 0 && second >= 0 && receiver >= 0 && other >= 0);
    selection(first, receiver, second, other);
    FILE *foreign = tmpfile();
    assert(foreign && !ftruncate(fileno(foreign), SPAN));
    assert(deliver(first, receiver, fileno(foreign)) == -1);
    fclose(foreign);
    struct desktop_pixels view;
    int plain = desktop_wayland_pool(first, SPAN);
    int fd = deliver(first, receiver, plain);
    long ptr = CALL(222, 0, BYTES, 3, MAP_SHARED, fd);
    assert(ptr > 0 && !desktop_wayland_pixels((void *)ptr, BYTES, &view));
    assert(!desktop_wayland_frame((void *)ptr));
    assert(!CALL(215, ptr, BYTES) && !CALL(57, fd) && !close(plain));
    int frame = desktop_wayland_frame_pool(first, SPAN);
    assert(frame >= 0 && deliver(second, other, frame) == -1);
    fd = deliver(first, receiver, frame);
    assert(fd >= 0 && deliver(first, receiver, frame) == -1);
    ptr = CALL(222, 0, BYTES, 3, MAP_PRIVATE, fd);
    assert(ptr > 0 && !desktop_wayland_pixels((void *)ptr, BYTES, &view));
    assert(!CALL(215, ptr, BYTES));
    ptr = CALL(222, 0, BYTES - P, 3, MAP_SHARED, fd, P);
    assert(ptr > 0 && !desktop_wayland_pixels((void *)ptr, BYTES - P, &view));
    assert(!CALL(215, ptr, BYTES - P));
    ptr = CALL(222, 0, BYTES, 3, MAP_SHARED, fd);
    assert(ptr > 0 && !CALL(57, fd) && !close(frame));
    assert(!desktop_wayland_frame((void *)(ptr - 1)));
    assert(desktop_wayland_frame((void *)ptr));
    assert(desktop_wayland_frame((void *)(ptr + BYTES - 1)));
    assert(!desktop_wayland_frame((void *)(ptr + BYTES)));
    assert(!desktop_wayland_pixels((void *)(ptr + 1), BYTES, &view));
    assert(!desktop_wayland_pixels((void *)ptr, BYTES - 1, &view));
    assert(!desktop_wayland_pixels((void *)ptr, BYTES + 1, &view));
    assert(!desktop_wayland_pixels((void *)ptr, SPAN, &view));
    assert(desktop_wayland_pixels((void *)ptr, BYTES, &view) && view.first);
    assert(view.span == SPAN && !munmap(view.alias, view.span));
    assert(desktop_wayland_pixels((void *)ptr, BYTES, &view) && !view.first);
    unsigned char *bytes = view.alias;
    memset((void *)ptr, 43, BYTES);
    assert(!memcmp(bytes, (void *)ptr, BYTES));
    assert(!CALL(226, ptr, BYTES, 0));
    assert(!desktop_wayland_frame((void *)ptr));
    assert(!desktop_wayland_pixels((void *)ptr, BYTES, &view));
    assert(!CALL(215, ptr, BYTES));
    assert(!desktop_wayland_pixels((void *)ptr, BYTES, &view));
    ordered(view, first, receiver, second, other);
    assert(bytes[0] == 43 && bytes[BYTES - 1] == 43 && !munmap(bytes, SPAN));
    desktop_wayland_disconnect(first);
    desktop_wayland_disconnect(second);
    desktop_events_reset();
    assert(desktop_wayland_complete(0));
    puts("PASS Wayland frame ticket, mapping extent, lifetime and peer release ordering");
}
#endif
