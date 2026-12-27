#ifdef LINXNU_DESKTOP_COMMANDS
#include "../threads/runtime.c"
#include "../macos/channel.h"
#include "../macos/session.h"
#include <assert.h>
#ifdef __APPLE__
#include <util.h>
#else
#include <pty.h>
#endif

const slot bundle_count = 0;

static int accessible(word pointer, word length, int writing) {
    return pointer > 1 && length && pointer + length > pointer && (!writing || pointer > 2);
}

static long issue(const word *r) {
    long result;
    return desktop_events_call(r, accessible, &result) ? result : session_call(r);
}

#define REQUEST(nr, ...) issue((word[9]){__VA_ARGS__, [8] = (nr)})

static long observe(struct pollfd *fds, int count, int ms) {
    long timeout[2] = {ms / 1000, ms % 1000 * 1000000L};
    return REQUEST(73, (word)fds, count, (word)timeout);
}

enum action_type { LOW_WRITE, HIGH_WRITE, WATCH_CREATE, LOW_REUSE, HIGH_REUSE, CLOSE_WRITE, CLOSE_WAKE };
struct change { enum action_type action; int reader, writer, counter; };

static void *advance(void *pointer) {
    struct change *change = pointer;
    assert(!pthread_mutex_lock(&lock));
    assert(polling);
    word value = 1;
    switch (change->action) {
    case LOW_WRITE:
        assert(REQUEST(64, change->writer, (word)"x", 1) == 1);
        break;
    case CLOSE_WRITE:
        assert(!REQUEST(57, change->reader));
        assert(REQUEST(64, change->writer, (word)"z", 1) == 1);
        break;
    case CLOSE_WAKE:
        assert(!REQUEST(57, change->reader) && !REQUEST(57, change->writer));
        assert(REQUEST(64, change->counter, (word)&value, sizeof value) == 8);
        break;
    case HIGH_WRITE:
        assert(REQUEST(64, change->counter, (word)&value, sizeof value) == 8);
        break;
    case WATCH_CREATE: {
        long fd = REQUEST(56, -100, (word)"/tmp/mixed", 0302, 0600);
        assert(fd >= 0 && !REQUEST(57, fd));
        break;
    }
    case LOW_REUSE:
        assert(!REQUEST(57, change->reader));
        assert(REQUEST(24, change->writer, change->reader, 0) == change->reader);
        break;
    case HIGH_REUSE:
        assert(!REQUEST(57, change->counter));
        assert(REQUEST(19, 1, 2048) == change->counter);
        break;
    }
    assert(!pthread_mutex_unlock(&lock));
    return NULL;
}

static void delayed(struct change c) {
    struct pollfd wait[] = {{c.reader, POLLIN, -1}, {c.counter, POLLIN, -1}};
    pthread_t worker;
    assert(!pthread_create(&worker, NULL, advance, &c));
    assert(observe(wait, 2, 5000) == 1);
    assert(!pthread_join(worker, NULL));
    int high = c.action == HIGH_WRITE || c.action == HIGH_REUSE;
    assert(!wait[!high].revents && wait[high].revents == (c.action < LOW_REUSE ? POLLIN : POLLNVAL));
}

struct event { uint32_t flags, padding; uint64_t data; };
enum { ONCE = 1u << 30, EDGE = 1u << 31 };

static long epoll_update(int queue, int op, int fd, uint32_t flags, word data) {
    struct event entry = {flags, 0, data};
    return REQUEST(21, queue, op, fd, (word)&entry);
}

static unsigned received(int queue, int ms) {
    struct event events[8];
    long count = REQUEST(22, queue, (word)events, 8, ms);
    assert(count >= 0 && count <= 8);
    unsigned result = 0;
    for (int i = 0; i < count; ++i) {
        assert(events[i].flags == POLLIN && !events[i].padding);
        assert(events[i].data < 32 && !(result & (1u << events[i].data)));
        result |= 1u << events[i].data;
    }
    return result;
}

static void delayed_queue(int queue, struct change c, unsigned expected) {
    pthread_t worker;
    assert(!pthread_create(&worker, NULL, advance, &c));
    assert(received(queue, 5000) == expected);
    assert(!pthread_join(worker, NULL));
}

static void mixed_queue(int counter, int master) {
    int old[2], fresh[2];
    assert(!session_call((word[9]){(word)old, 2048, [8] = 59}));
    assert(!session_call((word[9]){(word)fresh, 2048, [8] = 59}));
    int alias = (int)REQUEST(23, old[0]);
    int queue = (int)REQUEST(20, 0), outer = (int)REQUEST(20, 0);
    assert(alias >= 0 && queue >= SESSION_MAX && outer >= SESSION_MAX);
    assert(epoll_update(queue, 1, -1, POLLIN, 0) == -9 && epoll_update(queue, 1, INT_MAX, POLLIN, 0) == -9);
    assert(REQUEST(21, queue, 1, old[0], 1) == -14);
    assert(!epoll_update(queue, 1, old[0], POLLIN | ONCE, 0));
    assert(epoll_update(queue, 1, old[0], POLLIN, 0) == -17 && epoll_update(queue, 2, alias, 0, 0) == -2);
    assert(!epoll_update(queue, 1, alias, POLLIN | EDGE, 1));
    assert(!epoll_update(queue, 1, counter, POLLIN, 2));
    assert(!epoll_update(outer, 1, queue, POLLIN, 3) && epoll_update(queue, 1, outer, POLLIN, 4) == -40);
    assert(!received(outer, 5));
    struct pollfd wait[] = {{old[0], 0, -1}, {queue, POLLIN, -1}, {old[0], POLLIN, -1}};
    struct change change = {LOW_WRITE, old[0], old[1], counter};
    pthread_t worker;
    assert(!pthread_create(&worker, NULL, advance, &change));
    assert(observe(wait, 3, 5000) == 2 && !wait[0].revents && wait[1].revents == POLLIN &&
           wait[2].revents == POLLIN && !pthread_join(worker, NULL));
    assert(received(queue, 0) == 3);
    assert(!received(queue, 0) && !received(outer, 0));
    char bytes[2];
    assert(REQUEST(63, old[0], (word)bytes, 1) == 1);
    delayed_queue(outer, (struct change){LOW_WRITE, old[0], old[1], counter}, 8);
    assert(received(queue, 0) == 2 && !received(queue, 0));
    assert(!epoll_update(queue, 3, old[0], POLLIN, 0) && received(queue, 0) == 1);
    assert(REQUEST(63, alias, (word)bytes, 1) == 1);
    delayed_queue(queue, (struct change){CLOSE_WRITE, old[0], old[1], counter}, 3);
    assert(REQUEST(63, alias, (word)bytes, 1) == 1 && bytes[0] == 'z');
    assert(REQUEST(24, alias, old[0], 0) == old[0] && epoll_update(queue, 1, old[0], POLLIN, 0) == -17);
    assert(REQUEST(24, fresh[0], old[0], 0) == old[0]);
    assert(epoll_update(queue, 3, old[0], POLLIN, 4) == -2);
    assert(!epoll_update(queue, 1, old[0], POLLIN, 4));
    delayed_queue(queue, (struct change){LOW_WRITE, alias, old[1], counter}, 3);
    assert(REQUEST(63, alias, (word)bytes, 1) == 1);
    assert(REQUEST(64, fresh[1], (word)"y", 1) == 1 && received(queue, 0) == 16);
    assert(REQUEST(63, fresh[0], (word)bytes, 1) == 1 && bytes[0] == 'y');
    delayed_queue(queue, (struct change){CLOSE_WAKE, alias, old[1], counter}, 4);
    word value;
    assert(REQUEST(63, counter, (word)&value, sizeof value) == 8 && value == 1);
    int timer = (int)REQUEST(85, 1, 2048);
    long times[] = {0, 0, 0, 10000000};
    assert(timer >= SESSION_MAX && !epoll_update(queue, 1, timer, POLLIN, 5));
    assert(!REQUEST(86, timer, 0, (word)times) && received(queue, 5000) == 32);
    assert(!REQUEST(57, timer));
    assert(!epoll_update(queue, 1, 0, POLLIN, 6));
    assert(write(master, "p\n", 2) == 2 && received(queue, 5000) == 64);
    assert(REQUEST(63, 0, (word)bytes, 2) == 2 && !memcmp(bytes, "p\n", 2));
    assert(!REQUEST(21, queue, 2, 0, 0));
    assert(!REQUEST(57, fresh[1]));
    struct event event;
    assert(REQUEST(22, queue, (word)&event, 1, 1000) == 1 && event.data == 4 && (event.flags & POLLHUP));
    assert(!REQUEST(57, old[0]) && !REQUEST(57, fresh[0]) && !received(outer, 0));
    assert(!REQUEST(57, queue) && !REQUEST(57, outer));
    puts("PASS mixed Linux epoll with a PTY, nested queues, pipe aliases, close and reuse, edge and one-shot");
}

static void mixed_select(const int low[2], int counter) {
    enum { HIGH = SESSION_MAX / 64, WORDS = HIGH + 1 };
    int reader = (int)REQUEST(25, low[0], 0, SESSION_MAX - 1), pair[2];
    assert(reader == SESSION_MAX - 1 && counter == SESSION_MAX);
    assert(!REQUEST(199, 1, 2049, 0, (word)pair));
    assert(pair[0] == counter + 1 && pair[1] == counter + 2);
    int n = pair[0] + 1;
    word zero[2] = {0}, mask[] = {0, sizeof(word)}, delay[] = {0, 5000000};
    word wanted[WORDS] = {[HIGH - 1] = 1ul << 63, [HIGH] = 3};
    word reads[WORDS], writes[WORDS] = {[HIGH] = 7}, exceptions[WORDS];
    memcpy(reads, wanted, sizeof reads);
    assert(!REQUEST(72, SESSION_MAX, (word)reads, 0, 0, (word)zero));
    assert(!reads[HIGH - 1] && reads[HIGH] == 3);
    memcpy(reads, wanted, sizeof reads);
    struct timespec before, after;
    assert(!clock_gettime(CLOCK_MONOTONIC, &before));
    assert(!REQUEST(72, n, (word)reads, 0, 0, (word)delay, (word)mask));
    assert(!clock_gettime(CLOCK_MONOTONIC, &after));
    assert((after.tv_sec - before.tv_sec) * 1000000000L + after.tv_nsec - before.tv_nsec >= 4000000);
    assert(!memcmp(reads, (word[WORDS]){0}, sizeof reads));
    assert(REQUEST(64, low[1], (word)"x", 1) == 1 && REQUEST(64, pair[1], (word)"y", 1) == 1);
    memcpy(reads, wanted, sizeof reads);
    memcpy(exceptions, wanted, sizeof exceptions);
    long count = REQUEST(72, n, (word)reads, (word)writes, (word)exceptions, 0, (word)mask);
    if (count != 4)
        fprintf(stderr, "pselect6 returned %ld, read %lx/%lx, write %lx, except %lx/%lx\n",
                count, reads[HIGH - 1], reads[HIGH], writes[HIGH], exceptions[HIGH - 1], exceptions[HIGH]);
    assert(count == 4);
    wanted[HIGH] = 2;
    assert(!memcmp(reads, wanted, sizeof reads));
    assert(!memcmp(writes, (word[WORDS]){[HIGH] = 3}, sizeof writes));
    assert(!memcmp(exceptions, (word[WORDS]){0}, sizeof exceptions));
    int queue = (int)REQUEST(20, 0);
    assert(queue >= 0 && !epoll_update(queue, 1, reader, POLLIN | POLLPRI, 0));
    assert(!epoll_update(queue, 1, pair[0], POLLIN | POLLPRI, 1));
    assert(received(queue, 0) == 3 && !REQUEST(57, queue));
    char byte;
    assert(REQUEST(63, reader, (word)&byte, 1) == 1 && byte == 'x');
    assert(REQUEST(63, pair[0], (word)&byte, 1) == 1 && byte == 'y');
    assert(!REQUEST(57, pair[0]) && !REQUEST(57, pair[1]));
    assert(REQUEST(72, n, (word)reads, 0, 0, (word)zero) == -9);
    assert(!REQUEST(57, reader));
    assert(REQUEST(72, -1, 0, 0, 0, (word)zero) == -22);
    assert(REQUEST(72, n, 1, 0, 0, (word)zero) == -14);
    assert(REQUEST(72, n, 0, 2, 0, (word)zero) == -14);
    assert(REQUEST(72, n, 0, 0, 1, (word)zero) == -14);
    assert(REQUEST(72, n, 0, 0, 0, 1) == -14);
    assert(REQUEST(72, n, 0, 0, 0, (word)zero, 1) == -14);
    mask[0] = 1;
    assert(REQUEST(72, n, 0, 0, 0, (word)zero, (word)mask) == -14);
    mask[0] = (word)zero;
    mask[1] = 4;
    assert(REQUEST(72, n, 0, 0, 0, (word)zero, (word)mask) == -22);
    mask[1] = sizeof(word);
    assert(!REQUEST(72, n, 0, 0, 0, (word)zero, (word)mask));
    word all = ~0ul;
    mask[0] = (word)&all;
    assert(REQUEST(72, n, 0, 0, 0, (word)zero, (word)mask) == 0 && all == ~0ul);
    mask[0] = (word)zero;
    int pipefd[2];
    assert(!REQUEST(59, (word)pipefd, 0) && pipefd[0] < 64 && !REQUEST(57, pipefd[1]));
    word urgent = 1ul << pipefd[0];
    delay[1] = 5000000;
    assert(!clock_gettime(CLOCK_MONOTONIC, &before));
    assert(!REQUEST(72, pipefd[0] + 1, 0, 0, (word)&urgent, (word)delay, (word)mask));
    assert(!clock_gettime(CLOCK_MONOTONIC, &after));
    assert(!urgent && !delay[0] && !delay[1] && !REQUEST(57, pipefd[0]));
    assert((after.tv_sec - before.tv_sec) * 1000000000L + after.tv_nsec - before.tv_nsec >= 4000000);
    delay[1] = 1000000000;
    assert(REQUEST(72, n, 0, 0, 0, (word)delay) == -22);
    puts("PASS mixed Linux pselect6 with a pipe, event counter and socketpair across descriptor 256");
}

static void capacity(int reader) {
    if (sysconf(_SC_OPEN_MAX) < 384) return;
    enum { ALIASES = SESSION_MAX - 8, PIPES = 12 };
    struct pollfd fds[ALIASES + PIPES];
    int pipes[PIPES][2];
    for (int i = 0; i < ALIASES; ++i) {
        int copy = (int)REQUEST(23, reader);
        assert(copy >= 0);
        fds[i] = (struct pollfd){copy, POLLIN, 0};
    }
    for (int i = 0; i < PIPES; ++i) {
        assert(!REQUEST(59, (word)pipes[i], 2048));
        fds[ALIASES + i] = (struct pollfd){pipes[i][0], POLLIN, 0};
    }
    assert(!observe(fds, ALIASES + PIPES, 20));
    for (int i = 0; i < ALIASES + PIPES; ++i) assert(!REQUEST(57, fds[i].fd));
    for (int i = 0; i < PIPES; ++i) assert(!REQUEST(57, pipes[i][1]));
}

static void record_locks(int local, int mounted) {
    struct range {
        int16_t type, whence;
        int32_t reserved;
        int64_t start, length;
        int32_t pid, padding;
    };
    _Static_assert(sizeof(struct range) == SESSION_FLOCK, "Linux ARM64 flock size");
    const struct range writer = {.type = 1, .start = (1L << 33) + 9, .length = 7};
    struct { word before; struct range range; word after; } query = {41, writer, 43};
    assert(REQUEST(25, local, 5, (word)&query.range) == -22 && REQUEST(25, local, 6, (word)&writer) == -22);
    if (!mounted) return;
    const char *path = "/tmp/record-locks";
    int first = (int)REQUEST(56, -100, (word)path, 0302, 0600);
    int second = (int)REQUEST(56, -100, (word)path, 2, 0);
    assert(first >= 0 && second >= 0 && first != second && !REQUEST(35, -100, (word)path, 0));
    assert(REQUEST(25, first, 6, 1) == -14 && REQUEST(25, second, 5, 2) == -14);
    assert(!REQUEST(25, first, 6, (word)&writer));
    int alias = (int)REQUEST(23, first);
    assert(alias >= 0 && !REQUEST(57, first) && REQUEST(25, first, 5, (word)&query.range) == -9);
    assert(!REQUEST(25, alias, 5, (word)&query.range) && query.range.type == 2);
    query.range = (struct range){.start = writer.start + 1, .length = 1};
    assert(REQUEST(25, second, 6, (word)&query.range) == -11);
    assert(!REQUEST(25, second, 5, (word)&query.range));
    assert(query.range.type == 1 && !query.range.whence && query.range.start == writer.start &&
           query.range.length == writer.length && query.range.pid == -1 && query.before == 41 && query.after == 43);
    assert(!REQUEST(57, alias) && !REQUEST(25, second, 6, (word)&writer) && !REQUEST(57, second));
    puts("PASS Linux byte-range locks distinguish independent opens from duplicates and report the conflicting range");
}

static void notifications(int counter) {
    int watch = (int)REQUEST(26, 2048);
    assert(watch >= 0 && REQUEST(27, watch, (word)"/tmp", 0x100) == 1);
    int copy = (int)REQUEST(23, watch);
    assert(copy >= 0);
    struct pollfd fds[] = {{watch, POLLIN | POLLOUT, -1}, {copy, POLLOUT, -1}, {counter, POLLIN, -1}};
    assert(!observe(fds, 3, 0));
    delayed((struct change){WATCH_CREATE, copy, -1, counter});
    assert(observe(fds, 3, 0) == 1 && fds[0].revents == POLLIN && !fds[1].revents);
    struct { unsigned id, mask, cookie, length; char name[16]; } event;
    assert(REQUEST(63, watch, (word)&event, sizeof event) == sizeof event);
    assert(event.id == 1 && event.mask == 0x100 && event.length == 16 && !memcmp(event.name, "mixed", 6));
    assert(!observe(fds, 3, 0));
    int file = (int)REQUEST(56, -100, (word)"/tmp/mixed", 0, 0);
    assert(file >= 0);
    fds[0].fd = file;
    assert(observe(fds, 3, 0) == 1 && fds[0].revents == (POLLIN | POLLOUT));
    int queue = (int)REQUEST(20, 0);
    assert(queue >= SESSION_MAX && epoll_update(queue, 1, file, POLLIN, 0) == -1);
    assert(!REQUEST(57, file) && !REQUEST(35, -100, (word)"/tmp/mixed", 0));
    assert(!epoll_update(queue, 1, watch, POLLIN | POLLOUT | EDGE, 0) && !REQUEST(57, watch));
    assert(!epoll_update(queue, 1, counter, POLLIN, 1));
    for (int i = 0; i < 2; ++i) {
        assert(!received(queue, 0));
        delayed_queue(queue, (struct change){WATCH_CREATE, copy, -1, counter}, 1);
        assert(!received(queue, 0));
        assert(REQUEST(63, copy, (word)&event, sizeof event) == sizeof event);
        assert(event.mask == 0x100 && !memcmp(event.name, "mixed", 6));
        assert(!REQUEST(35, -100, (word)"/tmp/mixed", 0));
    }
    assert(!REQUEST(57, copy) && !received(queue, 0) && !REQUEST(57, queue));
    puts("PASS mixed Linux epoll delivered two inotify edges through a duplicate after closing the original");
    puts("PASS mixed Linux ppoll with a shared inotify queue, regular file and desktop counter");
}

static void terminal_sets(int master, int slave) {
    word input = 1, output = 0, except = 1;
    long timeout[2] = {0, 0};
    word args[6] = {1, (word)&input, (word)&output, (word)&except, (word)timeout, 0};
    assert(!terminal_select(slave, args, accessible));
    assert(!input && !output && !except);
    input = 1;
    args[2] = 2;
    assert(terminal_select(slave, args, accessible) == -14 && input == 1);
    args[2] = (word)&output;
    assert(write(master, "v\n", 2) == 2);
    timeout[0] = 2;
    assert(terminal_select(slave, args, accessible) == 1);
    assert(input == 1 && !output && !except);
    output = 1;
    assert(terminal_select(slave, args, accessible) == 2);
    assert(input == 1 && output == 1 && !except);
    char buf[2];
    assert(read(slave, buf, 2) == 2 && !memcmp(buf, "v\n", 2));
    puts("PASS terminal pselect6 with empty and active output sets");
}

int main(int argc, char **argv) {
    int low[2], master, slave, input = dup(0);
    int service = argc == 2 ? desktop_channel(argv[1]) : -1;
    assert(argc == 1 || (argc == 2 && service >= 3));
    assert(input >= 0 && !openpty(&master, &slave, NULL, NULL, NULL));
    terminal_sets(master, slave);
    assert(dup2(slave, 0) == 0 && !close(slave));
    assert(!session_begin(service, SESSION_SCRIPT, accessible, 0));
    assert(dup2(input, 0) == 0 && !close(input));
    assert(!session_call((word[9]){(word)low, 2048, [8] = 59}));
    int alias = (int)session_call((word[9]){low[0], [8] = 23});
    assert(alias >= 0 && alias < SESSION_MAX && desktop_events_start());
    assert(REQUEST(25, alias, 3) == 2048 && !REQUEST(25, alias, 4, 0));
    assert(!REQUEST(25, low[0], 3) && REQUEST(25, low[1], 3) == 2049);
    assert(REQUEST(25, low[0], 4, 512) == -22 && !REQUEST(25, low[0], 4, 2048));
    unsigned char empty;
    assert(REQUEST(25, alias, 3) == 2048 && REQUEST(63, alias, (word)&empty, 1) == -11);
    int counter = (int)REQUEST(19, 0, 2048);
    assert(counter >= SESSION_MAX);
    struct pollfd fds[] = {{low[0], POLLIN, -1}, {alias, POLLIN, -1}, {low[0], 0, -1},
                           {counter, POLLIN, -1}, {-1, POLLIN, -1}, {INT_MAX, 0, 0}};
    long timeout[2] = {0}, result;
    word args[9] = {(word)fds, 3, (word)timeout, [8] = 73};
    assert(!desktop_events_call(args, accessible, &result) && !session_call(args));
    assert(!observe(fds + 3, 2, 0));
    assert(observe(fds, 6, 0) == 1 && fds[5].revents == POLLNVAL);
    for (int i = 0; i < 5; ++i) assert(!fds[i].revents);
    assert(observe(fds, 5, -1) == -22);
    assert(REQUEST(73, (word)fds, 5, 1) == -14 && REQUEST(73, 2, 5, 0) == -14);
    assert(REQUEST(73, (word)fds, 5, 0, (word)&result, 4) == -22);
    assert(REQUEST(73, (word)fds, 5, 0, (word)&result, 8) == -95);
    assert(!pthread_mutex_lock(&lock));
    active = 1;
    record_locks(low[0], service >= 0);
    mixed_select(low, counter);
    capacity(low[0]);
    mixed_queue(counter, master);
    assert(!close(master));
    if (service >= 0) notifications(counter);
    struct timespec before, after;
    assert(!clock_gettime(CLOCK_MONOTONIC, &before));
    assert(!observe(fds, 5, 15));
    assert(!clock_gettime(CLOCK_MONOTONIC, &after));
    assert((after.tv_sec - before.tv_sec) * 1000000000L + after.tv_nsec - before.tv_nsec >= 14000000);
    int timer = (int)REQUEST(85, 1, 2048);
    long times[] = {0, 0, 0, 10000000};
    assert(timer >= SESSION_MAX && !REQUEST(86, timer, 0, (word)times));
    struct pollfd wake[] = {{low[0], POLLIN, 0}, {timer, POLLIN, 0}};
    assert(observe(wake, 2, 5000) == 1 && !wake[0].revents && wake[1].revents == POLLIN);
    assert(!REQUEST(57, timer));
    delayed((struct change){HIGH_WRITE, low[0], low[1], counter});
    word value;
    assert(REQUEST(63, counter, (word)&value, 8) == 8 && value == 1);
    delayed((struct change){LOW_WRITE, low[0], low[1], counter});
    assert(REQUEST(64, counter, (word)&value, 8) == 8 && observe(fds, 5, 0) == 3);
    assert(fds[0].revents == POLLIN && fds[1].revents == POLLIN && !fds[2].revents &&
           fds[3].revents == POLLIN && !fds[4].revents);
    char byte;
    assert(REQUEST(63, alias, (word)&byte, 1) == 1 && byte == 'x');
    assert(REQUEST(63, counter, (word)&value, 8) == 8 && value == 1);
    delayed((struct change){LOW_REUSE, low[0], low[1], counter});
    assert(!REQUEST(57, low[0]));
    delayed((struct change){HIGH_REUSE, alias, low[1], counter});
    assert(REQUEST(63, counter, (word)&value, 8) == 8 && value == 1);
    assert(!REQUEST(57, low[1]) && observe(fds, 5, 0) == 3);
    assert(fds[0].revents == POLLNVAL && (fds[1].revents & POLLHUP) && fds[2].revents == POLLNVAL);
    assert(!REQUEST(57, alias) && !REQUEST(57, counter));
    active = 0;
    assert(!pthread_mutex_unlock(&lock));
    desktop_events_reset();
    for (int i = 0; i < 3; ++i) assert(!REQUEST(57, i));
    puts("PASS mixed Linux ppoll with pipes, counters, timers, duplicates, delayed wake and descriptor reuse");
    return 0;
}
#endif
