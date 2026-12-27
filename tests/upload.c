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
    unsigned char reply[4096];
    struct iovec parts[2];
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

static int receive_fd(int peer) {
    assert(recvmsg(peer, &io.msg, MSG_DONTWAIT) == 1 && !io.msg.msg_flags);
    struct cmsghdr *c = CMSG_FIRSTHDR(&io.msg);
    assert(c && c->cmsg_level == SOL_SOCKET && c->cmsg_type == SCM_RIGHTS && c->cmsg_len == CMSG_LEN(sizeof(int)));
    int forwarded;
    memcpy(&forwarded, CMSG_DATA(c), sizeof forwarded);
    return forwarded;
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
    int forwarded = receive_fd(second);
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
    unsigned order;
};

static unsigned completed;

static void *busy;

static int read_ready(void *context) {
    return context != busy;
}

static int finish_read(void *context) {
    struct pending *task = context;
    ++task->checks;
    task->order = ++completed;
    return task->bytes[0] == task->value && task->bytes[BYTES - 1] == task->value;
}

static int read_finished(void *context) {
    struct pending *task = context;
    char byte;
    assert(recv(task->reader, &byte, 1, MSG_DONTWAIT) == -1 && errno == EAGAIN);
    return finish_read(context);
}

static void queued(struct desktop_pixels left, struct desktop_pixels right,
                   int peer, int receiver, int second, int other) {
    struct pending a = {left.alias, peer, 0, 43, 0};
    struct pending b = {right.alias, second, 0, 27, 0};
    struct pending c = a;
    assert(left.peer && right.peer && left.peer != right.peer);
    assert(!desktop_wayland_defer(left.peer, &a, NULL, read_finished));
    assert(!desktop_wayland_defer(left.peer, &a, read_ready, NULL));
    assert(desktop_wayland_defer(left.peer, &a, read_ready, read_finished));
    assert(desktop_wayland_defer(right.peer, &b, read_ready, read_finished));
    assert(desktop_wayland_defer(left.peer, &c, read_ready, read_finished));
    assert(!desktop_wayland_defer(right.peer, &a, read_ready, read_finished));
    assert(!a.checks && !b.checks && !c.checks);
    char value;
    assert(CALL(211, other, (word)&io.msg) == 1 && b.checks == 1 && !a.checks && !c.checks);
    assert(recv(second, &value, 1, MSG_DONTWAIT) == 1 && value == 'r');
    assert(CALL(64, receiver, (word)&io.indicator, 1) == 1 && a.checks == 1 && c.checks == 1);
    assert(recv(peer, &value, 1, MSG_DONTWAIT) == 1 && value == 'r');
    assert(b.order < a.order && a.order < c.order);
    busy = &a;
    assert(desktop_wayland_defer(left.peer, &a, read_ready, read_finished));
    assert(desktop_wayland_defer(right.peer, &b, read_ready, read_finished));
    assert(desktop_wayland_defer(left.peer, &c, read_ready, read_finished));
    assert(desktop_wayland_reap() && b.checks == 2 && a.checks == 1 && c.checks == 1);
    assert(desktop_wayland_reap() && b.checks == 2 && a.checks == 1 && c.checks == 1);
    assert(CALL(64, receiver, (word)&io.indicator, 1) == 1 && a.checks == 2 && c.checks == 2);
    assert(recv(peer, &value, 1, MSG_DONTWAIT) == 1 && value == 'r');
    assert(b.order < a.order && a.order < c.order);
    busy = NULL;
    assert(desktop_wayland_defer(left.peer, &a, read_ready, read_finished));
    assert(desktop_wayland_reap() && a.checks == 3 && desktop_wayland_complete(0) && a.checks == 3);
    puts("PASS ready imports retire without blocking busy peers or releasing their buffers early");
    enum { COUNT = 24 };
    struct pending batch[COUNT];
    unsigned before = completed;
    for (unsigned i = 0; i < COUNT; ++i) {
        batch[i] = (struct pending){left.alias, peer, 0, 43, 0};
        assert(desktop_wayland_defer(left.peer, &batch[i], read_ready, read_finished));
    }
    assert(completed > before && completed < before + COUNT);
    assert(desktop_wayland_complete(0) && completed == before + COUNT);
    for (unsigned i = 0; i < COUNT; ++i)
        assert(batch[i].checks == 1 && batch[i].order == before + i + 1);
    puts("PASS concurrent Wayland imports, ordered peer releases and bounded queue drains");
}

static void buffered(struct desktop_pixels left, struct desktop_pixels right,
                     int peer, int receiver, int second, int other) {
    struct pending a = {left.alias, peer, 0, 43, 0};
    struct pending b = {right.alias, second, 0, 27, 0};
    unsigned char received[sizeof io.reply];
    busy = &a;
    assert(desktop_wayland_defer_replies(left.peer, &a, read_ready, read_finished));
    io.indicator = 'a';
    assert(CALL(64, receiver, (word)&io.indicator, 1) == 1);
    io.indicator = 'b';
    assert(CALL(211, receiver, (word)&io.msg, MSG_DONTWAIT) == 1);
    io.indicator = 'c';
    busy = &b;
    assert(desktop_wayland_defer_replies(right.peer, &b, read_ready, read_finished));
    assert(CALL(64, other, (word)&io.indicator, 1) == 1);
    assert(!a.checks && !b.checks);
    assert(recv(second, received, sizeof received, MSG_DONTWAIT) == -1 && errno == EAGAIN);
    busy = &a;
    assert(desktop_wayland_progress() && b.checks == 1 && !a.checks);
    assert(recv(second, received, sizeof received, MSG_DONTWAIT) == 1 && received[0] == 'c');
    assert(recv(peer, received, sizeof received, MSG_DONTWAIT) == -1 && errno == EAGAIN);
    busy = NULL;
    assert(desktop_wayland_progress() && a.checks == 1 && b.order < a.order);
    assert(recv(peer, received, sizeof received, MSG_DONTWAIT) == 2 && !memcmp(received, "ab", 2));
    assert(desktop_wayland_progress() && a.checks == 1 && b.checks == 1);
    assert(recv(peer, received, sizeof received, MSG_DONTWAIT) == -1 && errno == EAGAIN);

    busy = &a;
    assert(desktop_wayland_defer_replies(left.peer, &a, read_ready, read_finished));
    memset(io.reply, 'x', sizeof io.reply);
    io.reply[0] = 'y';
    io.parts[0] = (struct iovec){io.reply + 1, sizeof io.reply - 1};
    io.parts[1] = (struct iovec){io.reply, 1};
    io.msg = (struct msghdr){.msg_iov = io.parts, .msg_iovlen = 2};
    assert(CALL(211, receiver, (word)&io.msg, MSG_DONTWAIT) == sizeof io.reply && a.checks == 1);
    memset(io.reply, 0, sizeof io.reply);
    assert(recv(peer, received, sizeof received, MSG_DONTWAIT) == -1 && errno == EAGAIN);
    assert(desktop_wayland_complete(left.peer) && a.checks == 2);
    assert(recv(peer, received, sizeof received, MSG_DONTWAIT) == sizeof received);
    memset(io.reply, 'x', sizeof io.reply);
    io.reply[sizeof io.reply - 1] = 'y';
    assert(!memcmp(received, io.reply, sizeof received));
    busy = NULL;
    assert(desktop_wayland_defer(left.peer, &a, read_ready, read_finished));
    assert(desktop_wayland_progress() && a.checks == 2);
    assert(desktop_wayland_complete(left.peer) && a.checks == 3);

    struct pending c = a;
    busy = &a;
    assert(desktop_wayland_defer_replies(left.peer, &a, read_ready, read_finished));
    io.indicator = 'd';
    assert(CALL(64, receiver, (word)&io.indicator, 1) == 1);
    busy = &c;
    assert(desktop_wayland_defer_replies(left.peer, &c, read_ready, read_finished));
    io.indicator = 'e';
    assert(CALL(64, receiver, (word)&io.indicator, 1) == 1);
    assert(desktop_wayland_progress() && a.checks == 4 && c.checks == 3);
    assert(recv(peer, received, sizeof received, MSG_DONTWAIT) == -1 && errno == EAGAIN);
    busy = NULL;
    assert(desktop_wayland_progress() && c.checks == 4 && a.order < c.order);
    assert(recv(peer, received, sizeof received, MSG_DONTWAIT) == 2 && !memcmp(received, "de", 2));

    int ends[2];
    assert(!pipe(ends) && !fcntl(ends[1], F_SETFL, O_NONBLOCK));
    int writer = deliver(peer, receiver, ends[1]);
    assert(writer >= 0 && !close(ends[1]));
    busy = &a;
    assert(desktop_wayland_defer_replies(left.peer, &a, read_ready, read_finished));
    assert(CALL(64, receiver, (word)&io.indicator, 1) == 1 && a.checks == 4);
    assert(CALL(211, receiver, (word)&io.msg, MSG_DONTWAIT) == 1 && a.checks == 5);
    assert(recv(peer, received, 1, MSG_DONTWAIT) == 1 && received[0] == 'P');
    int forwarded = receive_fd(peer);
    assert(!close(forwarded) && !CALL(57, writer) && !close(ends[0]));
    busy = NULL;
    io.indicator = 'r';
    io.msg = (struct msghdr){.msg_iov = &io.vec, .msg_iovlen = 1};
    puts("PASS Wayland replies preserve copied bytes and peer order until import completion");
}

static void backpressure(struct desktop_pixels frame, int peer, int receiver) {
    struct pending task = {frame.alias, peer, 0, 43, 0};
    io.parts[0] = (struct iovec){io.reply, sizeof io.reply};
    io.msg = (struct msghdr){.msg_iov = io.parts, .msg_iovlen = 1};
    size_t sent = 0;
    for (;;) {
        long n = CALL(211, receiver, (word)&io.msg, MSG_DONTWAIT);
        if (n == -11) break;
        assert(n > 0 && sent < 16 << 20);
        sent += (size_t)n;
    }
    assert(sent);
    busy = &task;
    assert(desktop_wayland_defer_replies(frame.peer, &task, read_ready, finish_read));
    assert(CALL(211, receiver, (word)&io.msg, MSG_DONTWAIT) == -11 && task.checks == 1);
    while (sent) {
        ssize_t n = recv(peer, io.reply, sizeof io.reply, MSG_DONTWAIT);
        assert(n > 0 && (size_t)n <= sent);
        sent -= (size_t)n;
    }
    io.msg = (struct msghdr){.msg_iov = &io.vec, .msg_iovlen = 1};
    busy = NULL;
    assert(desktop_wayland_progress() && desktop_wayland_complete(0));
    assert(recv(peer, io.reply, sizeof io.reply, MSG_DONTWAIT) == -1 && errno == EAGAIN);
    puts("PASS full Wayland socket applies backpressure without accepting a deferred reply");
}

static struct desktop_pixels registered_frame(int peer, int receiver) {
    int frame = desktop_wayland_frame_pool(peer, SPAN);
    assert(frame >= 0);
    int fd = deliver(peer, receiver, frame);
    long ptr = CALL(222, 0, BYTES, 3, MAP_SHARED, fd);
    assert(ptr > 0 && !CALL(57, fd) && !close(frame));
    memset((void *)ptr, 27, BYTES);
    struct desktop_pixels view;
    assert(desktop_wayland_pixels((void *)ptr, BYTES, &view) && view.first);
    assert(!CALL(215, ptr, BYTES));
    return view;
}

static void ordered(struct desktop_pixels view, int peer, int receiver, int second, int other) {
    struct desktop_pixels right = registered_frame(second, other);
    struct pending task = {view.alias, peer, 0, 43, 0};
    io.indicator = 'r';
    io.vec = (struct iovec){&io.indicator, 1};
    io.msg = (struct msghdr){.msg_iov = &io.vec, .msg_iovlen = 1};
    queued(view, right, peer, receiver, second, other);
    buffered(view, right, peer, receiver, second, other);
    backpressure(view, peer, receiver);
    assert(!desktop_wayland_defer(0, &task, read_ready, read_finished));
    assert(desktop_wayland_defer(view.peer, &task, read_ready, read_finished));
    assert(!desktop_wayland_defer(view.peer, &task, read_ready, read_finished));
    char value;
    assert(CALL(64, other, (word)&io.indicator, 1) == 1 && !task.checks);
    assert(recv(second, &value, 1, MSG_DONTWAIT) == 1 && value == 'r');
    assert(CALL(64, receiver, (word)&io.indicator, 1) == 1 && task.checks == 1);
    assert(recv(peer, &value, 1, MSG_DONTWAIT) == 1 && value == 'r');
    assert(desktop_wayland_defer(view.peer, &task, read_ready, read_finished));
    assert(CALL(211, receiver, (word)&io.msg) == 1 && task.checks == 2);
    assert(recv(peer, &value, 1, MSG_DONTWAIT) == 1 && value == 'r');
    struct pending last = {view.alias, peer, 0, 43, 0}, independent = {right.alias, second, 0, 27, 0};
    ++task.value;
    assert(desktop_wayland_defer(view.peer, &task, read_ready, read_finished));
    assert(desktop_wayland_defer(right.peer, &independent, read_ready, read_finished));
    assert(desktop_wayland_defer(view.peer, &last, read_ready, read_finished));
    assert(!desktop_wayland_reap() && task.checks == 3 && last.checks == 0 && independent.checks == 1);
    assert(CALL(211, receiver, (word)&io.msg) == -5 && task.checks == 3);
    assert(last.checks == 1 && task.order < last.order && independent.checks == 1);
    assert(CALL(64, receiver, (word)&io.indicator, 1) == -5 && task.checks == 3);
    assert(!desktop_wayland_defer(view.peer, &last, read_ready, read_finished));
    assert(recv(peer, &value, 1, MSG_DONTWAIT) == -1 && errno == EAGAIN);
    assert(CALL(211, other, (word)&io.msg) == 1 && task.checks == 3);
    assert(independent.checks == 1 && desktop_wayland_complete(right.peer));
    assert(recv(second, &value, 1, MSG_DONTWAIT) == 1 && value == 'r');
    assert(!desktop_wayland_complete(0) && independent.checks == 1 && last.checks == 1);
    assert(!munmap(right.alias, right.span));
}

static int start(void) {
    assert(desktop_events_start());
    int server = CALL(198, AF_UNIX, SOCK_STREAM);
    io.name = (struct sockaddr_un){.sun_family = AF_UNIX, .sun_path = "/tmp/wayland-43"};
    assert(server >= 0 && !CALL(200, server, (word)&io.name, sizeof io.name));
    assert(!CALL(201, server, 2));
    return server;
}

static void shutdown_pending(void) {
    int server = start();
    int peer = desktop_listener_connect(DESKTOP_WAYLAND, 0);
    int receiver = CALL(202, server);
    assert(peer >= 0 && receiver >= 0);
    struct desktop_pixels frame = registered_frame(peer, receiver);
    struct pending a = {frame.alias, peer, 0, 27, 0}, b = a;
    assert(desktop_wayland_defer(frame.peer, &a, read_ready, read_finished));
    assert(desktop_wayland_defer(frame.peer, &b, read_ready, read_finished));
    desktop_events_reset();
    assert(a.checks == 1 && b.checks == 1 && a.order < b.order);
    assert(!munmap(frame.alias, frame.span) && !close(peer));
    assert(desktop_wayland_complete(0));
    puts("PASS Wayland shutdown completed remaining frame reads before disconnect");
}

static void interrupted_reply(int failed) {
    int server = start();
    int peer = desktop_listener_connect(DESKTOP_WAYLAND, 0);
    int receiver = CALL(202, server);
    assert(peer >= 0 && receiver >= 0);
    struct desktop_pixels frame = registered_frame(peer, receiver);
    struct pending a = {frame.alias, peer, 0, 28, 0}, b = {frame.alias, peer, 0, 27, 0};
    if (failed) assert(desktop_wayland_defer_replies(frame.peer, &a, read_ready, read_finished));
    busy = &b;
    assert(desktop_wayland_defer_replies(frame.peer, &b, read_ready, finish_read));
    assert(CALL(64, receiver, (word)&io.indicator, 1) == 1 && !a.checks && !b.checks);
    if (failed) {
        assert(!desktop_wayland_progress() && a.checks == 1 && !b.checks);
        assert(!recv(peer, io.reply, sizeof io.reply, MSG_DONTWAIT));
    }
    desktop_wayland_disconnect(peer);
    busy = NULL;
    assert(desktop_wayland_progress() == !failed);
    assert(desktop_wayland_complete(0) == !failed && b.checks == 1 && a.checks == failed);
    desktop_events_reset();
    assert(desktop_wayland_complete(0) && !munmap(frame.alias, frame.span));
    puts(failed ? "PASS failed import canceled a later buffered reply" :
                  "PASS disconnected Wayland peer released its deferred reply");
}

int main(void) {
    int server = start();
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
    shutdown_pending();
    interrupted_reply(0);
    interrupted_reply(1);
}
#endif
