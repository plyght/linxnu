#ifdef LINXNU_DESKTOP_COMMANDS
#include "../threads/runtime.c"
#include "../macos/channel.h"
#include "../macos/session.h"
#include <assert.h>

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

enum action_type { LOW_WRITE, HIGH_WRITE, WATCH_CREATE, LOW_REUSE, HIGH_REUSE };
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
    assert(!REQUEST(57, file) && !REQUEST(35, -100, (word)"/tmp/mixed", 0));
    assert(!REQUEST(57, copy) && !REQUEST(57, watch));
    puts("PASS mixed Linux ppoll with a shared inotify queue, regular file and desktop counter");
}

int main(int argc, char **argv) {
    int low[2];
    int service = argc == 2 ? desktop_channel(argv[1]) : -1;
    assert(argc == 1 || (argc == 2 && service >= 3));
    assert(!session_begin(service, SESSION_SCRIPT, accessible, 0));
    assert(!session_call((word[9]){(word)low, 2048, [8] = 59}));
    int alias = (int)session_call((word[9]){low[0], [8] = 23});
    assert(alias >= 0 && alias < SESSION_MAX && desktop_events_start());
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
    capacity(low[0]);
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
