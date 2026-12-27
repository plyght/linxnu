#define _GNU_SOURCE
#include "events.h"
#ifdef LINXNU_DESKTOP_COMMANDS
#include "session.h"
#include "channel.h"
#include <netinet/in.h>
#include <netinet/tcp.h>
#ifdef __APPLE__
#include <util.h>
#else
#include <pty.h>
#endif
#include <sys/wait.h>
#include "../wayland/pool.h"
#endif
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>

typedef unsigned long word;
enum {
#ifdef LINXNU_DESKTOP_COMMANDS
    FIRST = SESSION_MAX, SESSION_POLLS = SESSION_MAX,
#else
    FIRST = 64, SESSION_POLLS = 0,
#endif
    COUNT = 192, LIMIT = FIRST + COUNT, WATCHES = 1024, VECTORS = 64,
    NB = 2048, CE = 524288, IN = 1, PRI = 2, OUT = 4, ERR = 8, HUP = 16, NVAL = 32, RDHUP = 8192,
    ONCE = 1u << 30, TASKS = IN | PRI | OUT | RDHUP | ERR | HUP,
    NS = 1000000000, MS = 1000000
};

static const uint32_t EDGE = 1u << 31;

enum kind {
    FREE, COUNTER, TIMER, SIGNALS, QUEUE, READER, WRITER, DISPLAY, SHARED,
    UNBOUND, LISTENER, PEER, LOCKFILE, MASTER, UNLINKING
};

struct event {
    uint32_t flags, padding;
    uint64_t data;
};

struct object {
    enum kind kind;
    int refs, flags, handle, semaphore, monotonic, cursor;
    uint64_t value, deadline, interval, mask;
    word size, identity, client;
#ifdef LINXNU_WINIT
    word frame_peer;
#endif
    int seals, readonly, maps, passcred, reuseaddr, locked, imported, temporary, peer_pid, native_pipe, domain;
#ifdef LINXNU_DESKTOP_COMMANDS
    int resolver, report_errors, display_listener, display_client, gdk_pool;
#endif
    struct node *node;
    char address[108], peer[108];
};

struct slot {
    struct object *obj;
    int cloexec;
    word generation;
};

struct watch {
    struct object *queue, *target;
    struct session_file *file;
    int fd, disabled;
    uint32_t seen;
    struct event event;
};

struct linux_pollfd {
    int32_t fd;
    int16_t events, revents;
};

struct survey {
    struct pollfd fds[SESSION_POLLS + COUNT + 2];
    nfds_t count;
    uint64_t until;
    uint32_t bits[COUNT];
    int scanned[COUNT];
};

struct request {
    struct iovec vec[VECTORS];
    int count;
    word total;
};

struct linux_time {
    int64_t sec, nsec;
};

struct signal_info {
    uint32_t signo, error, code, pid;
    unsigned char rest[112];
};

_Static_assert(sizeof(struct event) == 16 && sizeof(struct linux_pollfd) == 8 &&
               sizeof(struct iovec) == 16 && sizeof(struct signal_info) == 128,
               "AArch64 events");
_Static_assert(SESSION_POLLS + COUNT + 2 <= THREAD_POLL_LIMIT, "Combined desktop and session wait");

static struct slot slots[COUNT];
static struct object objects[COUNT];
static struct watch watches[WATCHES];
static word generation;
static pthread_mutex_t signal_lock = PTHREAD_MUTEX_INITIALIZER;
static int channel[2] = {-1, -1};
static uint64_t posted, pending;
static void display_reset(void);
static int wayland_pipe_client(void);
static void listeners_start(void);
static void listeners_stop(void);
static void detach(struct object *);
static void peer_closed(word);
static void backing_closed(struct object *);
static long backing_control(struct object *, const word *);
static long backing_io(struct object *, struct request *, int);
#ifdef LINXNU_WINIT
static long wayland_reply(word, int, const struct iovec *, size_t);
#endif

static long failure(int error) {
    switch (error) {
    case EBADF: return -9;
    case EINTR: return -4;
    case EINVAL: return -22;
    case EAGAIN: return -11;
    case EMFILE: case ENFILE: return -24;
    case ENOMEM: return -12;
    case EPIPE: return -32;
    case ECONNRESET: return -104;
    case EPERM: return -1;
    case EACCES: return -13;
    case ENOTSOCK: return -88;
    case EDESTADDRREQ: return -89;
    case EMSGSIZE: return -90;
    case EPROTOTYPE: return -91;
    case ENOPROTOOPT: return -92;
    case EPROTONOSUPPORT: return -93;
    case EOPNOTSUPP: return -95;
    case EAFNOSUPPORT: return -97;
    case EADDRINUSE: return -98;
    case EADDRNOTAVAIL: return -99;
    case ENETDOWN: return -100;
    case ENETUNREACH: return -101;
    case ENETRESET: return -102;
    case ECONNABORTED: return -103;
    case ENOBUFS: return -105;
    case EISCONN: return -106;
    case ENOTCONN: return -107;
    case ESHUTDOWN: return -108;
    case ETIMEDOUT: return -110;
    case ECONNREFUSED: return -111;
    case EHOSTDOWN: return -112;
    case EHOSTUNREACH: return -113;
    case EALREADY: return -114;
    case EINPROGRESS: return -115;
    default: return -5;
    }
}

static int configure(int fd) {
    int flags = fcntl(fd, F_GETFL);
    return flags < 0 || fcntl(fd, F_SETFL, flags | O_NONBLOCK) || fcntl(fd, F_SETFD, FD_CLOEXEC);
}

static void close_pair(int *pair) {
    close(pair[0]);
    close(pair[1]);
    pair[0] = pair[1] = -1;
}

static int peer_uid, peer_gid;
static char runtime_dir[40] = "/tmp";

#ifdef LINXNU_DESKTOP_COMMANDS
unsigned desktop_user_id(void) {
    return (unsigned)peer_uid;
}
#endif

const char *desktop_runtime_relative(const char *path) {
    size_t n = strlen(runtime_dir);
    return !strncmp(path, runtime_dir, n) && (!path[n] || path[n] == '/') ? path + n : NULL;
}

void desktop_identity(int uid, int gid) {
    peer_uid = uid;
    peer_gid = gid;
#if defined(LINXNU_WINIT_ROOT) || defined(LINXNU_QT_ROOT)
    if (uid) snprintf(runtime_dir, sizeof runtime_dir, "/run/user/%d", uid);
    else strcpy(runtime_dir, "/tmp");
#endif
}

int desktop_events_start(void) {
    pthread_mutex_lock(&signal_lock);
    int ready = channel[0] < 0 && !pipe(channel);
    if (ready && (configure(channel[0]) || configure(channel[1]))) {
        close_pair(channel);
        ready = 0;
    }
    pthread_mutex_unlock(&signal_lock);
    if (ready) listeners_start();
    return ready;
}

#ifdef LINXNU_DESKTOP_COMMANDS
static struct {
    int slave, life[2], unlocked, started;
    word number, pending;
    pid_t child;
} terminal = {.slave = -1, .life = {-1, -1}};
static int terminal_notice = -1;
static int terminal_membership = -1;
#if defined(LINXNU_CLIENT_EGL) || defined(LINXNU_SPAWN)
void desktop_terminal_exec(int *fds, int restore) {
    if (restore) {
        terminal_notice = fds[0];
        terminal_membership = fds[1];
    } else {
        fds[0] = terminal_notice;
        fds[1] = terminal_membership;
    }
}
#endif
static int join_terminal(void);

static void discard_terminal(void) {
    if (terminal.slave >= 0) close(terminal.slave);
    if (terminal.life[0] >= 0) close(terminal.life[0]);
    if (terminal.life[1] >= 0) close(terminal.life[1]);
    terminal.slave = -1;
    terminal.life[0] = terminal.life[1] = -1;
    terminal.number = terminal.pending = 0;
    terminal.child = terminal.unlocked = terminal.started = 0;
}

int desktop_terminal_active(void) {
    return terminal.number != 0;
}

void desktop_terminal_fork(int pid) {
    if (!pid && terminal_membership >= 0) {
        close(terminal_membership);
        terminal_membership = -1;
    }
    if (!pid && terminal_notice >= 0) {
        close(terminal_notice);
        terminal_notice = -1;
    }
    if (!terminal.number) return;
    if (terminal.child) {
        if (!pid) discard_terminal();
        return;
    }
    if (pid) {
        close(terminal.life[1]);
        close(terminal.slave);
        terminal.life[1] = terminal.slave = -1;
        terminal.child = pid;
    } else {
        close(terminal.life[0]);
        terminal_notice = terminal.life[1];
        terminal.life[0] = terminal.life[1] = -1;
        terminal.child = -1;
    }
}

int desktop_terminal_session(void) {
    if (terminal.child != -1 || terminal.slave < 0 || terminal.started) return -38;
    int member = join_terminal();
    if (member < 0) return -1;
    pid_t pid = setsid();
    if (pid < 0) {
        close(member);
        return -1;
    }
    terminal_membership = member;
    terminal.started = 1;
    return pid;
}

int desktop_terminal_slave(const char *path, word flags) {
    if (!terminal.started || !terminal.unlocked || terminal.slave < 0 ||
        (flags & ~(word)(CE | 131072 | 256)) != 2) return -2;
    char name[48];
    snprintf(name, sizeof name, "/dev/pts/%lu", terminal.number);
    if (strcmp(name, path)) return -2;
    int slave = terminal.slave;
    terminal.slave = -1;
    return slave;
}

static long terminal_interrupt(struct survey *s, word blocked) {
    while (terminal.pending & ~blocked) {
        int bit = __builtin_ctzl(terminal.pending & ~blocked);
        terminal.pending &= ~(1ul << bit);
        word handler = session_terminal_handler(bit + 1);
        if (handler > 1) return thread_interrupt_masked(bit + 1, handler, 0);
    }
    if (terminal.child <= 0 || terminal.life[0] < 0 || (blocked & (1ul << 16))) return 0;
    struct pollfd fd = {terminal.life[0], POLLIN, 0};
    if (poll(&fd, 1, 0) < 0) return failure(errno);
    if (!fd.revents) {
        s->fds[s->count++] = fd;
        return 0;
    }
    unsigned char byte;
    ssize_t n;
    do n = read(fd.fd, &byte, 1); while (n < 0 && errno == EINTR);
    if (n) return -5;
    close(terminal.life[0]);
    terminal.life[0] = -1;
    siginfo_t event = {0};
    int rc;
    do rc = waitid(P_PID, (id_t)terminal.child, &event, WEXITED | WNOWAIT); while (rc && errno == EINTR);
    if (rc || event.si_pid != terminal.child) return 0;
    word handler = session_terminal_handler(17);
    return handler > 1 ? thread_interrupt_masked(17, handler, 0) : 0;
}
#endif

void desktop_events_reset(void) {
#ifdef LINXNU_DESKTOP_COMMANDS
    discard_terminal();
    desktop_command_requests(-1, 0, 0);
    for (int i = 0; i < COUNT; ++i) {
        if (objects[i].kind == UNLINKING) session_shm_close((int)objects[i].identity);
        if (objects[i].resolver) close(objects[i].resolver);
    }
#endif
    listeners_stop();
    display_reset();
    for (int i = 0; i < COUNT; ++i)
        if (objects[i].kind != FREE && objects[i].handle >= 0) close(objects[i].handle);
    memset(objects, 0, sizeof objects);
    memset(slots, 0, sizeof slots);
    memset(watches, 0, sizeof watches);
    generation = 0;
    pthread_mutex_lock(&signal_lock);
    if (channel[0] >= 0) close_pair(channel);
    pending = posted = 0;
    pthread_mutex_unlock(&signal_lock);
}

static int allowed_signal(int number) {
    return number > 0 && number <= 64 && number != 9 && number != 19;
}

int desktop_events_signal(int number) {
    if (!allowed_signal(number)) return 0;
    pthread_mutex_lock(&signal_lock);
    int ok = channel[1] >= 0;
    if (ok && !posted) {
        unsigned char byte = 1;
        ssize_t rc;
        do rc = write(channel[1], &byte, 1); while (rc < 0 && errno == EINTR);
        ok = rc == 1;
    }
    if (ok) posted |= UINT64_C(1) << (number - 1);
    pthread_mutex_unlock(&signal_lock);
    return ok;
}

static void signal_pending(void) {
    pthread_mutex_lock(&signal_lock);
    if (posted) {
        unsigned char byte;
        ssize_t rc;
        do rc = read(channel[0], &byte, 1); while (rc < 0 && errno == EINTR);
        if (rc == 1) {
            pending |= posted;
            posted = 0;
        }
    }
    pthread_mutex_unlock(&signal_lock);
}

static void notify(void) {
    if (channel[0] >= 0) thread_interrupt_io(channel[0]);
}

static void refresh(struct object *o, uint32_t bits) {
    for (int i = 0; i < WATCHES; ++i)
        if (watches[i].target == o) watches[i].seen &= ~bits;
    notify();
}

#ifdef LINXNU_DESKTOP_COMMANDS
struct session_file {
    enum kind kind;
    int refs, fd, handle;
    uint32_t edges;
};

static struct session_file descriptions[SESSION_MAX], *aliases[SESSION_MAX];

static struct session_file *session_file(int fd) {
    if (aliases[fd]) return aliases[fd];
    for (int i = 0; i < SESSION_MAX; ++i) {
        if (descriptions[i].refs) continue;
        descriptions[i] = (struct session_file){.refs = 1, .fd = fd, .handle = -1};
        return aliases[fd] = &descriptions[i];
    }
    return NULL;
}

void desktop_session_duplicate(int src, int dst) {
    struct session_file *file = session_file(src);
    if (!file) return;
    aliases[dst] = file;
    ++file->refs;
}

void desktop_session_close(int fd) {
    struct session_file *file = aliases[fd];
    if (!file) return;
    aliases[fd] = NULL;
    if (!--file->refs) {
        if (file->handle < 0) return;
        for (int i = 0; i < WATCHES; ++i)
            if (watches[i].file == file) watches[i] = (struct watch){0};
    } else {
        if (file->fd != fd) return;
        for (int i = 0; i < SESSION_MAX; ++i) {
            if (aliases[i] != file) continue;
            file->fd = i;
            if (file->handle < 0) return;
            file->handle = session_pollfd(i, POLLIN | POLLOUT).fd;
            break;
        }
    }
    notify();
}

void desktop_session_io(int fd, int reading, long result) {
    struct session_file *file = aliases[fd];
    uint32_t bits = reading ? IN : OUT;
    if (!file || !(file->edges & bits) || (result < 0 && result != -11)) return;
    struct pollfd p = {file->handle, reading ? POLLIN : POLLOUT, 0};
    if (result != -11 && poll(&p, 1, 0) != 0) return;
    file->edges &= ~bits;
    for (int i = 0; i < WATCHES; ++i)
        if (watches[i].file == file) watches[i].seen &= ~bits;
    notify();
}

static long session_target(int fd, struct session_file **out) {
    if (fd < 0 || fd >= SESSION_MAX) return -9;
    struct pollfd p = session_pollfd(fd, POLLIN | POLLOUT);
    if (p.fd < 0) return p.revents & POLLNVAL ? -9 : -1;
    struct session_file *file = session_file(fd);
    if (!file) return -28;
    if (file->handle < 0) {
        struct stat st;
        if (fstat(p.fd, &st)) return failure(errno);
        if (!(p.events & POLLOUT)) file->kind = READER;
        else if (S_ISFIFO(st.st_mode)) {
            int flags = fcntl(p.fd, F_GETFL);
            if (flags < 0) return failure(errno);
            switch (flags & O_ACCMODE) {
            case O_RDONLY: file->kind = READER; break;
            case O_WRONLY: file->kind = WRITER; break;
            default: file->kind = MASTER; break;
            }
        } else if (S_ISSOCK(st.st_mode)) file->kind = PEER;
        else if (S_ISCHR(st.st_mode) && isatty(p.fd)) file->kind = MASTER;
        else return -1;
        file->fd = fd;
        file->handle = p.fd;
    }
    *out = file;
    return 0;
}
#endif

static int in_range(int fd) {
    return fd >= FIRST && fd < LIMIT;
}

static struct object *lookup(int fd) {
    return in_range(fd) ? slots[fd - FIRST].obj : NULL;
}

static int reserve_fd(int minimum) {
    for (int fd = minimum < FIRST ? FIRST : minimum; fd < LIMIT; ++fd)
        if (!lookup(fd)) return fd;
    return -24;
}

static int install(int fd, struct object *o, int flags) {
    slots[fd - FIRST] = (struct slot){o, !!(flags & CE), ++generation};
    ++o->refs;
    return fd;
}

static int create(enum kind kind, int flags, int handle) {
    int fd = reserve_fd(FIRST);
    if (fd < 0) return fd;
    for (int i = 0; i < COUNT; ++i) {
        if (objects[i].kind != FREE) continue;
        objects[i] = (struct object){.kind = kind, .flags = flags & NB, .handle = handle};
        return install(fd, &objects[i], flags);
    }
    return -24;
}

#ifdef LINXNU_DESKTOP_COMMANDS
int desktop_shm_open(int fd) {
    if (!wayland_pipe_client()) return -95;
    int local = create(UNLINKING, CE, -1);
    if (local >= 0) lookup(local)->identity = (word)fd;
    return local;
}

int desktop_terminal_master(word flags) {
    if (channel[0] < 0) return -6;
    if (!wayland_pipe_client()) {
        int client = 0;
        while (client < COUNT && !objects[client].display_client) ++client;
        if (client == COUNT) return -6;
    }
    if ((flags & ~(word)(CE | 131072 | 0400 | NB)) != 2) return -22;
    if (terminal.number) return -16;
    int master, slave;
    if (openpty(&master, &slave, NULL, NULL, NULL)) return (int)failure(errno);
    int life[2] = {-1, -1};
    int ok = master >= 3 && slave >= 3 && !configure(master) && !fcntl(slave, F_SETFD, FD_CLOEXEC) &&
             !pipe(life) && !configure(life[0]) && !configure(life[1]);
    int rc = ok ? create(MASTER, (int)flags, master) : -5;
    if (rc < 0) {
        if (life[0] >= 0) close_pair(life);
        close(master);
        close(slave);
        return rc;
    }
    terminal.slave = slave;
    terminal.number = lookup(rc)->identity = (word)rc;
    memcpy(terminal.life, life, sizeof life);
    return rc;
}

static long master_ioctl(struct object *o, const word *r, thread_range valid) {
    if (r[1] == 0x5414) {
        uint16_t fields[4];
        if (!valid(r[2], sizeof fields, 0)) return -14;
        memcpy(fields, (void *)r[2], sizeof fields);
        struct winsize size = { fields[0], fields[1], fields[2], fields[3] };
        return ioctl(o->handle, TIOCSWINSZ, &size) ? -25 : 0;
    }
    if (r[1] == 0x80045430) {
        uint32_t number = (uint32_t)o->identity;
        if (!valid(r[2], sizeof number, 1)) return -14;
        memcpy((void *)r[2], &number, sizeof number);
        return 0;
    }
    if (r[1] == 0x40045431 && terminal.slave >= 0 && o->identity == terminal.number) {
        int lock;
        if (!valid(r[2], sizeof lock, 0)) return -14;
        memcpy(&lock, (void *)r[2], sizeof lock);
        terminal.unlocked = !lock;
        return 0;
    }
    return -25;
}
#endif

static void release(int fd) {
    struct object *o = lookup(fd);
    slots[fd - FIRST] = (struct slot){0};
    if (!--o->refs) {
#ifdef LINXNU_DESKTOP_COMMANDS
        if (o->kind == MASTER && o->identity == terminal.number && !terminal.child) discard_terminal();
        if (o->kind == UNLINKING) session_shm_close((int)o->identity);
        if (o->resolver) close(o->resolver);
#endif
        if (o->node) detach(o);
        if (o->client) peer_closed(o->client);
        if (o->kind == SHARED) {
            backing_closed(o);
            return;
        }
        if (o->handle >= 0) {
            thread_interrupt_io(o->handle);
            close(o->handle);
        }
        for (int i = 0; i < WATCHES; ++i) {
            if (watches[i].queue == o || watches[i].target == o)
                watches[i] = (struct watch){0};
        }
        *o = (struct object){0};
    }
    notify();
}

static int duplicate(struct object *o, int minimum, int flags) {
    if (minimum < 0 || minimum >= LIMIT) return -22;
    int fd = reserve_fd(minimum);
    return fd < 0 ? fd : install(fd, o, flags);
}

static long control(const word *r, int fd, struct object *o) {
    struct slot *s = &slots[fd - FIRST];
    switch ((int)r[1]) {
    case 0: return duplicate(o, (int)r[2], 0);
    case 1: return s->cloexec;
    case 2: s->cloexec = (int)r[2] & 1; return 0;
    case 3:
        if (o->kind == LOCKFILE || o->kind == PEER || o->kind == UNBOUND ||
            o->kind == LISTENER || o->kind == DISPLAY) return o->flags | 131072 | 2;
        if (o->kind == SHARED) return o->flags | 131072 | (o->readonly ? 0 : 2);
        return o->flags | (o->kind == READER ? 0 : o->kind == WRITER ? 1 : 2);
    case 4:
        if (r[2] & ~(word)(NB | 131072 | 3)) return -22;
        o->flags = (int)r[2] & NB;
        notify();
        return 0;
    case 1030: return duplicate(o, (int)r[2], CE);
    case 1033: case 1034: return backing_control(o, r);
    default: return -22;
    }
}

static int pair_create(int *pair) {
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, pair)) return (int)failure(errno);
    int bad = configure(pair[0]) || configure(pair[1]);
#ifdef __APPLE__
    int yes = 1;
    bad = bad || setsockopt(pair[0], SOL_SOCKET, SO_NOSIGPIPE, &yes, sizeof yes) ||
          setsockopt(pair[1], SOL_SOCKET, SO_NOSIGPIPE, &yes, sizeof yes);
#endif
    if (bad) {
        int error = errno;
        close_pair(pair);
        return (int)failure(error);
    }
    return 0;
}

static int pipe_writer(int fd) {
#ifdef __APPLE__
    return !fcntl(fd, F_SETNOSIGPIPE, 1);
#else
    (void)fd;
    return 1;
#endif
}

static long pipe_create(const word *r, thread_range valid) {
    if (r[1] & ~(word)(NB | CE)) return -22;
    if (!valid(r[0], 8, 1)) return -14;
    int pair[2], fds[2], native = wayland_pipe_client();
    if (native) {
        if (pipe(pair)) return failure(errno);
        if (configure(pair[0]) || configure(pair[1]) || !pipe_writer(pair[1])) {
            int error = errno;
            close_pair(pair);
            return failure(error);
        }
    } else {
        int rc = pair_create(pair);
        if (rc) return rc;
    }
    fds[0] = create(READER, (int)r[1], pair[0]);
    if (fds[0] < 0) {
        close_pair(pair);
        return fds[0];
    }
    fds[1] = create(WRITER, (int)r[1], pair[1]);
    if (fds[1] < 0) {
        release(fds[0]);
        close(pair[1]);
        return fds[1];
    }
    lookup(fds[0])->native_pipe = lookup(fds[1])->native_pipe = native;
    memcpy((void *)r[0], fds, sizeof fds);
    return 0;
}

static uint64_t now(int monotonic) {
    struct timespec stamp;
    if (clock_gettime(monotonic ? CLOCK_MONOTONIC : CLOCK_REALTIME, &stamp)) return 0;
    return (uint64_t)stamp.tv_sec * NS + stamp.tv_nsec;
}

static int from_time(struct linux_time t, uint64_t *n) {
    if (t.sec < 0 || t.nsec < 0 || t.nsec >= NS ||
        (uint64_t)t.sec > (INT64_MAX - (uint64_t)t.nsec) / NS) return 0;
    *n = (uint64_t)t.sec * NS + t.nsec;
    return 1;
}

static struct linux_time to_time(uint64_t n) {
    return (struct linux_time){(int64_t)(n / NS), (int64_t)(n % NS)};
}

static long relative(thread_range valid, word pointer, uint64_t *until) {
    if (!pointer) {
        *until = UINT64_MAX;
        return 0;
    }
    struct linux_time t;
    uint64_t delta;
    if (!valid(pointer, sizeof t, 0)) return -14;
    memcpy(&t, (void *)pointer, sizeof t);
    if (!from_time(t, &delta)) return -22;
    *until = now(1) + delta;
    return 0;
}

static uint64_t update_timer(struct object *o) {
    if (!o->deadline) return 0;
    uint64_t current = now(o->monotonic);
    if (current >= o->deadline) {
        uint64_t ticks = 1;
        if (o->interval) ticks += (current - o->deadline) / o->interval;
        o->value += ticks;
        o->deadline = o->interval ? o->deadline + ticks * o->interval : 0;
    }
    return o->deadline ? o->deadline - current : 0;
}

static long timer(const word *r, thread_range valid, struct object *o) {
    if (o->kind != TIMER) return -22;
    int set = r[8] == 86;
    word output = set ? r[3] : r[1];
    struct linux_time spec[2];
    uint64_t value = 0, interval = 0;
    if (set) {
        if (r[1] & ~1ul) return -22;
        if (!valid(r[2], sizeof spec, 0)) return -14;
        memcpy(spec, (void *)r[2], sizeof spec);
        if (!from_time(spec[0], &interval) || !from_time(spec[1], &value)) return -22;
        if (value && !r[1]) value += now(o->monotonic);
    }
    if (output || !set) {
        if (!valid(output, sizeof spec, 1)) return -14;
        spec[0] = to_time(o->interval);
        spec[1] = to_time(update_timer(o));
        memcpy((void *)output, spec, sizeof spec);
    }
    if (set) {
        o->interval = interval;
        o->deadline = value;
        o->value = 0;
        refresh(o, IN);
    }
    return 0;
}

static long signal_fd(const word *r, thread_range valid) {
    if (r[2] != 8 || r[3] & ~(word)(CE | NB)) return -22;
    if (!valid(r[1], 8, 0)) return -14;
    uint64_t mask;
    memcpy(&mask, (void *)r[1], 8);
    mask &= ~((UINT64_C(1) << 8) | (UINT64_C(1) << 18));
    int fd = (int)r[0], fresh = fd == -1;
    if (fresh) {
        fd = create(SIGNALS, (int)r[3], -1);
        if (fd < 0) return fd;
    }
    struct object *o = lookup(fd);
    if (!o) return -9;
    if (o->kind != SIGNALS) return -22;
    o->mask = mask;
    refresh(o, IN);
    return fd;
}

static long signal_self(const word *r) {
    if ((int)r[0] != getpid()) return -1;
    int number = (int)r[1];
    if (!number) return 0;
    if (!allowed_signal(number)) return -22;
    uint64_t bit = UINT64_C(1) << (number - 1);
    for (int i = 0; i < COUNT; ++i) {
        if (objects[i].kind == SIGNALS && (objects[i].mask & bit)) {
            pending |= bit;
            notify();
            return 0;
        }
    }
#ifdef LINXNU_DESKTOP_COMMANDS
    if (desktop_terminal_active() && number != 17 && session_terminal_handler(number)) {
        terminal.pending |= bit;
        notify();
        return 0;
    }
#endif
    return -95;
}

static int depth(struct object *o, int *levels) {
    int index = (int)(o - objects);
    if (levels[index]) return levels[index];
    levels[index] = 6;
    int deepest = 1;
    for (int i = 0; i < WATCHES; ++i) {
        struct watch *w = &watches[i];
        if (w->queue != o || !w->target || w->target->kind != QUEUE) continue;
        int child = depth(w->target, levels);
        if (child >= 5) return 6;
        if (child >= deepest) deepest = child + 1;
    }
    return levels[index] = deepest;
}

static int cyclic(void) {
    int levels[COUNT] = {0};
    for (int i = 0; i < COUNT; ++i)
        if (objects[i].kind == QUEUE && depth(&objects[i], levels) > 5) return 1;
    return 0;
}

static long epoll_control(const word *r, thread_range valid, struct object *o) {
    int op = (int)r[1], fd = (int)r[2];
    struct object *target = lookup(fd);
    if (o->kind != QUEUE || target == o || op < 1 || op > 3) return -22;
    struct session_file *file = NULL;
    if (!target) {
#ifdef LINXNU_DESKTOP_COMMANDS
        long status = session_target(fd, &file);
        if (status) return status;
#else
        return -9;
#endif
    } else if (target->kind == SHARED || target->kind == LOCKFILE) return -1;
    struct event event = {0};
    if (op != 2) {
        if (!valid(r[3], sizeof event, 0)) return -14;
        memcpy(&event, (void *)r[3], sizeof event);
        if (event.flags & ~(TASKS | ONCE | EDGE)) return -22;
        if (target && !target->domain) event.flags &= ~PRI;
#ifdef LINXNU_DESKTOP_COMMANDS
        if (file && session_tcp_handle(fd) < 0) event.flags &= ~PRI;
#endif
    }
    struct watch *slot = NULL, *match = NULL;
    for (int i = 0; i < WATCHES; ++i) {
        struct watch *w = &watches[i];
        if (!w->queue && !slot) slot = w;
        if (w->queue == o && w->fd == fd && w->target == target && w->file == file) {
            match = w;
            break;
        }
    }
    if (op == 1 && match) return -17;
    if (op != 1 && !match) return -2;
    if (op == 2) *match = (struct watch){0};
    else {
        if (!match) match = slot;
        if (!match) return -28;
        *match = (struct watch){.queue = o, .target = target, .file = file, .fd = fd, .event = event};
        if (op == 1 && target && target->kind == QUEUE && cyclic()) {
            *match = (struct watch){0};
            return -40;
        }
    }
    refresh(o, IN);
    return 0;
}

static int wait_survey(struct survey *s) {
    int timeout = -1;
    if (s->until != UINT64_MAX) {
        uint64_t current = now(1);
        if (current >= s->until) return 0;
        uint64_t ms = (s->until - current + MS - 1) / MS;
        timeout = ms > INT_MAX ? INT_MAX : (int)ms;
    }
    if (channel[0] < 0) return -5;
    s->fds[s->count++] = (struct pollfd){channel[0], POLLIN, 0};
    int rc = thread_poll(s->fds, s->count, timeout);
    return rc < 0 ? (int)failure(errno) : 0;
}

static void watch_timer(struct object *o, struct survey *s) {
    uint64_t base = now(1);
    uint64_t remaining = update_timer(o);
    if (!remaining) return;
    uint64_t until = base + remaining;
    if (s->until > until) s->until = until;
}

static short interests(uint32_t mask) {
    short result = 0;
    if (mask & IN) result |= POLLIN;
    if (mask & PRI) result |= POLLPRI;
    if (mask & OUT) result |= POLLOUT;
#ifdef POLLRDHUP
    if (mask & RDHUP) result |= POLLRDHUP;
#else
    if (mask & RDHUP) result |= POLLIN;
#endif
    return result;
}

static nfds_t observe(struct survey *s, struct pollfd fd) {
    nfds_t i = 0;
    while (i < s->count && s->fds[i].fd != fd.fd) ++i;
    if (i == s->count) s->fds[s->count++] = fd;
    else s->fds[i].events |= fd.events;
    return i;
}

static uint32_t host_ready(enum kind kind, int handle, struct survey *s, uint32_t mask, uint32_t seen) {
    if (kind != DISPLAY && kind != PEER) mask &= ~RDHUP;
    short flags = interests(mask);
    if (kind == READER || kind == LISTENER) flags &= ~POLLOUT;
    if (kind == WRITER) flags &= ~POLLIN;
    struct pollfd fd = {handle, flags, 0};
    if (poll(&fd, 1, 0) < 0) return ERR;
    uint32_t bits = 0;
    if (fd.revents & POLLIN) bits |= IN;
    if (fd.revents & POLLPRI) bits |= PRI;
    if (fd.revents & POLLOUT) bits |= OUT;
#ifdef POLLRDHUP
    if (fd.revents & POLLRDHUP) bits |= RDHUP;
#else
    if ((mask & RDHUP) && (fd.revents & POLLIN)) {
        unsigned char byte;
        if (!recv(handle, &byte, 1, MSG_PEEK | MSG_DONTWAIT)) bits |= RDHUP;
        else if (!(mask & IN) || (seen & IN)) flags &= ~POLLIN;
    }
#endif
    if (fd.revents & (POLLERR | POLLNVAL)) bits |= ERR;
    if (fd.revents & POLLHUP) {
        if (kind == WRITER) bits |= ERR;
        else bits |= HUP | RDHUP;
    }
    if (!(bits & (mask | ERR | HUP) & ~seen) && !(bits & (HUP | ERR))) {
        flags &= interests(mask & ~(seen & bits));
        fd.events = flags;
        observe(s, fd);
    }
    return bits;
}

static uint32_t ready(struct object *, struct survey *, uint32_t);

static uint32_t watch_ready(struct watch *w, struct survey *s) {
    if (w->disabled) return 0;
    uint32_t mask = (w->event.flags & TASKS) | ERR | HUP;
    uint32_t bits;
#ifdef LINXNU_DESKTOP_COMMANDS
    if (w->file) bits = host_ready(w->file->kind, w->file->handle, s, mask, w->seen);
    else
#endif
    if (w->target->handle >= 0)
        bits = host_ready(w->target->kind, w->target->handle, s, mask, w->seen);
    else bits = ready(w->target, s, mask);
    bits &= mask;
    w->seen &= bits;
    return bits & ~w->seen;
}

static uint32_t ready(struct object *o, struct survey *s, uint32_t mask) {
    int index = (int)(o - objects);
    if (s->scanned[index]) return s->bits[index];
    uint32_t bits = 0;
    switch (o->kind) {
    case QUEUE:
        for (int i = 0; i < WATCHES; ++i) {
            struct watch *w = &watches[i];
            if (w->queue == o && watch_ready(w, s)) {
                bits = IN;
                break;
            }
        }
        break;
    case TIMER:
        watch_timer(o, s);
        if (o->value) bits = IN;
        break;
    case COUNTER:
        if (o->value) bits |= IN;
        if (o->value < UINT64_MAX - 1) bits |= OUT;
        break;
    case SIGNALS:
        if (pending & o->mask) bits = IN;
        break;
    case SHARED: case LOCKFILE: bits = IN | OUT; break;
    case UNBOUND: bits = OUT | HUP; break;
    case READER: case WRITER: case DISPLAY: case LISTENER: case PEER: case MASTER:
        if (!o->domain) mask &= ~PRI;
        return host_ready(o->kind, o->handle, s, mask, 0);
    default: break;
    }
    s->scanned[index] = 1;
    return s->bits[index] = bits;
}

static long check_mask(thread_range valid, word pointer, word size) {
    if (!pointer) return 0;
    if (size != 8) return -22;
    return valid(pointer, 8, 0) ? -95 : -14;
}

#ifdef LINXNU_DESKTOP_COMMANDS
static long empty_mask(thread_range valid, word pointer, word size) {
    long rc = check_mask(valid, pointer, size);
    if (rc != -95) return rc;
    word bits;
    memcpy(&bits, (void *)pointer, sizeof bits);
    return bits ? -95 : 0;
}
#endif

static long epoll_wait_for(const word *r, thread_range valid, int fd, struct object *o) {
    int maximum = (int)r[2];
    if (o->kind != QUEUE || maximum < 1 || maximum > INT_MAX / (int)sizeof(struct event)) return -22;
    long rc;
#ifdef LINXNU_DESKTOP_COMMANDS
    if (desktop_terminal_active()) rc = empty_mask(valid, r[4], r[5]);
    else
#endif
        rc = check_mask(valid, r[4], r[5]);
    if (rc) return rc;
    if (maximum > WATCHES) maximum = WATCHES;
    uint64_t until;
    if (r[8] == 441) {
        rc = relative(valid, r[3], &until);
        if (rc) return rc;
    } else {
        int timeout = (int)r[3];
        until = timeout < 0 ? UINT64_MAX : now(1) + (uint64_t)timeout * MS;
    }
    word token = slots[fd - FIRST].generation;
    for (;;) {
        if (slots[fd - FIRST].generation != token) return -9;
        if (!valid(r[1], maximum * sizeof(struct event), 1)) return -14;
        signal_pending();
        struct survey s = {.until = until};
#ifdef LINXNU_DESKTOP_COMMANDS
        if (r[4]) {
            long status = terminal_interrupt(&s, 0);
            if (status) return status;
        }
#endif
#ifdef LINXNU_BUS
        if (pending & (1ul << 14)) {
            long status = bus_interrupt();
            if (status != -11) {
                pending &= ~(1ul << 14);
                return status;
            }
        }
#endif
        int count = 0, origin = o->cursor;
        for (int i = 0; i < WATCHES && count < maximum; ++i) {
            int index = (origin + i) % WATCHES;
            struct watch *w = &watches[index];
            if (w->queue != o) continue;
            uint32_t bits = watch_ready(w, &s);
            if (!bits) continue;
            struct event event = {bits, 0, w->event.data};
            memcpy((void *)(r[1] + count * sizeof event), &event, sizeof event);
            ++count;
            if (w->event.flags & ONCE) w->disabled = 1;
            if (w->event.flags & EDGE) {
                w->seen |= bits;
#ifdef LINXNU_DESKTOP_COMMANDS
                if (w->file) w->file->edges |= bits;
#endif
            }
            o->cursor = (index + 1) % WATCHES;
        }
        if (count) {
            refresh(o, IN);
            return count;
        }
        if (until <= now(1)) return 0;
        rc = wait_survey(&s);
        if (rc) return rc;
    }
}

static long poll_ready(struct linux_pollfd *pollset, word count, uint64_t until, word blocked) {
#ifndef LINXNU_DESKTOP_COMMANDS
    (void)blocked;
#endif
    word tokens[LIMIT];
    long rc = 0;
    struct survey s = {0};
#ifdef LINXNU_DESKTOP_COMMANDS
    int low = 0;
    short session_masks[SESSION_MAX];
#endif
    for (word i = 0; i < count; ++i) {
        int fd = pollset[i].fd;
        if (in_range(fd)) tokens[i] = slots[fd - FIRST].generation;
#ifdef LINXNU_DESKTOP_COMMANDS
        else if (fd >= 0) {
            low = 1;
            struct pollfd local = session_pollfd(fd, pollset[i].events);
            pollset[i].revents = local.revents;
            tokens[i] = local.fd < 0 ? LIMIT : observe(&s, local);
        }
#endif
    }
#ifdef LINXNU_DESKTOP_COMMANDS
    if (s.count && poll(s.fds, s.count, 0) < 0) return failure(errno);
    nfds_t sessions = s.count;
    for (nfds_t i = 0; i < sessions; ++i) session_masks[i] = s.fds[i].events;
#endif
    while (!rc) {
        signal_pending();
        s.count = 0;
#ifdef LINXNU_DESKTOP_COMMANDS
        if (low) {
            for (word i = 0; i < count; ++i) {
                int fd = pollset[i].fd;
                if (fd < 0 || in_range(fd)) continue;
                if (tokens[i] < sessions) {
                    short mask = (pollset[i].events & (IN | OUT | PRI)) | ERR | HUP | NVAL;
                    pollset[i].revents = s.fds[tokens[i]].revents & mask;
                }
                if (pollset[i].revents) ++rc;
            }
            if (!rc) {
                s.count = sessions;
                for (nfds_t i = 0; i < sessions; ++i) s.fds[i].events = session_masks[i];
            }
        }
#endif
        s.until = until;
        memset(s.scanned, 0, sizeof s.scanned);
        for (word i = 0; i < count; ++i) {
            int fd = pollset[i].fd;
            if (fd < 0) pollset[i].revents = 0;
            if (!in_range(fd)) continue;
            struct object *o = lookup(fd);
            uint32_t mask = (pollset[i].events & TASKS) | ERR | HUP;
            if (!o || slots[fd - FIRST].generation != tokens[i])
                pollset[i].revents = NVAL;
            else pollset[i].revents = (short)(ready(o, &s, mask) & mask);
            if (pollset[i].revents) ++rc;
        }
#ifdef LINXNU_DESKTOP_COMMANDS
        if (terminal.number) {
            long status = terminal_interrupt(&s, blocked);
            if (status) return status;
        }
#endif
        if (rc || until <= now(1)) break;
        rc = wait_survey(&s);
    }
    return rc;
}

static int poll_many(const word *r, thread_range valid, long *result) {
    struct linux_pollfd pollset[LIMIT];
    if (r[1] > LIMIT) {
        *result = -22;
        return 1;
    }
    word bytes = r[1] * sizeof pollset[0];
    if (bytes && (!valid(r[0], bytes, 0) || !valid(r[0], bytes, 1))) {
        *result = -14;
        return 1;
    }
    if (bytes) memcpy(pollset, (void *)r[0], bytes);
    int high = 0, low = 0;
    for (word i = 0; i < r[1]; ++i) {
        int fd = pollset[i].fd;
        if (in_range(fd)) high = 1;
        else if (fd >= 0) low = 1;
    }
    if (!high && low) return 0;
#ifndef LINXNU_DESKTOP_COMMANDS
    if (low) {
        *result = -95;
        return 1;
    }
#endif
    uint64_t until;
    long rc = check_mask(valid, r[3], r[4]);
    if (!rc) rc = relative(valid, r[2], &until);
    if (!rc) rc = poll_ready(pollset, r[1], until, 0);
    if (rc >= 0 && bytes) {
        if (!valid(r[0], bytes, 1)) rc = -14;
        else memcpy((void *)r[0], pollset, bytes);
    }
    *result = rc;
    return 1;
}

#ifdef LINXNU_DESKTOP_COMMANDS
static long select_sets(const word *r, thread_range valid, word blocked) {
    enum { BITS = 8 * sizeof(word), WORDS = (LIMIT + BITS - 1) / BITS };
    if (r[0] > LIMIT) return -22;
    word sets[3][WORDS] = {0};
    word bytes = ((r[0] + BITS - 1) / BITS) * sizeof(word);
    uint64_t until;
    long rc = relative(valid, r[4], &until);
    if (rc) return rc;
    for (int i = 0; i < 3; ++i) {
        word address = r[i + 1];
        if (!bytes || !address) continue;
        if (!valid(address, bytes, 0) || !valid(address, bytes, 1)) return -14;
        memcpy(sets[i], (void *)address, bytes);
    }
    struct linux_pollfd pollset[LIMIT];
    static const short interests[] = {IN, OUT, PRI};
    static const short ready[] = {IN | HUP | ERR, OUT | ERR, PRI};
    word count = 0;
    for (word fd = 0; fd < r[0]; ++fd) {
        short events = 0;
        for (int i = 0; i < 3; ++i)
            if (sets[i][fd / BITS] & (1ul << (fd % BITS))) events |= interests[i];
        if (events) pollset[count++] = (struct linux_pollfd){(int)fd, events, 0};
    }
    memset(sets, 0, sizeof sets);
    long bits = 0;
    while (!bits) {
        rc = poll_ready(pollset, count, until, blocked);
        if (rc < 0) return rc;
        if (!rc) break;
        for (word j = 0; j < count; ++j) {
            struct linux_pollfd p = pollset[j];
            if (!p.revents) continue;
            if (p.revents & NVAL) return -9;
            for (int i = 0; i < 3; ++i) {
                if (!(p.events & interests[i]) || !(p.revents & ready[i])) continue;
                sets[i][p.fd / BITS] |= 1ul << (p.fd % BITS);
                ++bits;
            }
            if (p.revents & (HUP | ERR)) pollset[j].fd = -1;
        }
    }
    for (int i = 1; i <= 3; ++i)
        if (bytes && r[i] && !valid(r[i], bytes, 1)) return -14;
    for (int i = 1; i <= 3; ++i)
        if (bytes && r[i]) memcpy((void *)r[i], sets[i - 1], bytes);
    if (r[4] && valid(r[4], sizeof(struct linux_time), 1)) {
        uint64_t current = now(1);
        struct linux_time left = to_time(until > current ? until - current : 0);
        memcpy((void *)r[4], &left, sizeof left);
    }
    return bits;
}

static long select_many(const word *r, thread_range valid) {
    word mask[2], blocked;
    if (!r[5]) return select_sets(r, valid, 0);
    if (!valid(r[5], sizeof mask, 0)) return -14;
    memcpy(mask, (void *)r[5], sizeof mask);
    if (!mask[0]) return select_sets(r, valid, 0);
    if (mask[1] != sizeof blocked) return -22;
    if (!valid(mask[0], sizeof blocked, 0)) return -14;
    memcpy(&blocked, (void *)mask[0], sizeof blocked);
    if (!blocked) return select_sets(r, valid, 0);
    static const int signals[] = {SIGHUP, SIGINT, SIGQUIT, SIGALRM, SIGTERM, SIGWINCH};
    sigset_t native, saved;
    sigemptyset(&native);
    for (size_t i = 0; i < sizeof signals / sizeof *signals; ++i) {
        int number = signals[i];
        if ((blocked & (1ul << (number - 1))) && session_terminal_handler(number) > 1)
            sigaddset(&native, number);
    }
    int err = pthread_sigmask(SIG_BLOCK, &native, &saved);
    if (err) return failure(err);
    long result = select_sets(r, valid, blocked);
    err = pthread_sigmask(SIG_SETMASK, &saved, NULL);
    return err ? failure(err) : result;
}
#endif

static long vectors(struct request *req, thread_range valid, word pointer, word count) {
    if (count > VECTORS) return -22;
    if (count && !valid(pointer, count * sizeof req->vec[0], 0)) return -14;
    if (count) memcpy(req->vec, (void *)pointer, count * sizeof req->vec[0]);
    req->count = (int)count;
    req->total = 0;
    for (int i = 0; i < req->count; ++i) {
        if (req->vec[i].iov_len > (word)INT_MAX - req->total) return -22;
        req->total += req->vec[i].iov_len;
    }
    return 0;
}

static int accessible(const struct request *req, thread_range valid, int receive) {
    for (int i = 0; i < req->count; ++i) {
        const struct iovec *v = &req->vec[i];
        if (v->iov_len && !valid((word)v->iov_base, v->iov_len, receive)) return 0;
    }
    return 1;
}

static void transfer(struct request *req, int receive, word offset, void *buffer, word length) {
    unsigned char *bytes = buffer;
    for (int i = 0; i < req->count && length; ++i) {
        struct iovec *v = &req->vec[i];
        if (offset >= v->iov_len) {
            offset -= v->iov_len;
            continue;
        }
        word n = v->iov_len - offset;
        if (n > length) n = length;
        unsigned char *data = (unsigned char *)v->iov_base + offset;
        if (receive) memcpy(data, bytes, n);
        else memcpy(bytes, data, n);
        bytes += n;
        length -= n;
        offset = 0;
    }
}

static int send_flags(void) {
#ifdef __APPLE__
    return 0;
#else
    return MSG_NOSIGNAL;
#endif
}

static ssize_t pipe_output(int fd, struct request *req) {
#ifdef __APPLE__
    return writev(fd, req->vec, req->count);
#else
    sigset_t mask, old;
    sigemptyset(&mask);
    sigaddset(&mask, SIGPIPE);
    int error = pthread_sigmask(SIG_BLOCK, &mask, &old);
    if (error) {
        errno = error;
        return -1;
    }
    ssize_t rc = writev(fd, req->vec, req->count);
    error = errno;
    if (rc < 0 && error == EPIPE && !sigismember(&old, SIGPIPE)) {
        struct timespec zero = {0};
        while (sigtimedwait(&mask, NULL, &zero) < 0 && errno == EINTR) {}
    }
    pthread_sigmask(SIG_SETMASK, &old, NULL);
    errno = error;
    return rc;
#endif
}

#ifdef LINXNU_DESKTOP_COMMANDS
static long name_query(struct object *, struct request *);
#endif

static long stream_io(struct object *o, struct request *req, int receive) {
    if (!req->total) return 0;
#ifdef LINXNU_DESKTOP_COMMANDS
    if (o->resolver && !receive) return name_query(o, req);
#endif
#ifdef LINXNU_WINIT
    if (!receive && o->client) {
        long held = wayland_reply(o->client, o->handle, req->vec, req->count);
        if (held) return held;
    }
#endif
    struct msghdr msg = {.msg_iov = req->vec, .msg_iovlen = req->count};
    ssize_t rc;
    if (o->native_pipe)
        rc = receive ? readv(o->handle, req->vec, req->count) : pipe_output(o->handle, req);
    else if (o->kind == MASTER)
        rc = receive ? readv(o->handle, req->vec, req->count) : writev(o->handle, req->vec, req->count);
    else
        rc = receive ? recvmsg(o->handle, &msg, MSG_DONTWAIT) :
                       sendmsg(o->handle, &msg, MSG_DONTWAIT | send_flags());
    if (rc < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK) {
            refresh(o, receive ? IN : OUT);
            return -11;
        }
        return failure(errno);
    }
    if (rc) {
        struct pollfd fd = {o->handle, receive ? POLLIN : POLLOUT, 0};
        if (poll(&fd, 1, 0) == 0) refresh(o, receive ? IN : OUT);
        else notify();
    }
    return rc;
}

static long io_once(struct object *o, struct request *req, int receive, struct survey *s) {
    if (o->kind == SHARED) return backing_io(o, req, receive);
    if (o->kind == LOCKFILE) return receive ? 0 : -95;
    if (o->kind == UNBOUND || o->kind == LISTENER) return -107;
    if (o->kind == READER || o->kind == WRITER || o->kind == DISPLAY || o->kind == PEER || o->kind == MASTER) {
        if ((o->kind == READER && !receive) || (o->kind == WRITER && receive)) return -9;
        long rc = stream_io(o, req, receive);
        if (rc == -11) s->fds[s->count++] = (struct pollfd){o->handle, receive ? POLLIN : POLLOUT, 0};
        return rc;
    }
    if (o->kind == QUEUE) return -22;
    if (o->kind == SIGNALS) {
        if (!receive || req->total < sizeof(struct signal_info)) return -22;
        signal_pending();
        word size = 0;
        while ((pending & o->mask) && req->total - size >= sizeof(struct signal_info)) {
            unsigned bit = (unsigned)__builtin_ctzll(pending & o->mask);
            pending &= ~(UINT64_C(1) << bit);
            struct signal_info info = {.signo = bit + 1, .pid = (uint32_t)getpid()};
            transfer(req, 1, size, &info, sizeof info);
            size += sizeof info;
        }
        if (!size) return -11;
        for (int i = 0; i < WATCHES; ++i)
            if (watches[i].target && watches[i].target->kind == SIGNALS) watches[i].seen &= ~IN;
        notify();
        return (long)size;
    }
    if (req->total < 8) return -22;
    uint64_t value;
    if (!receive) {
        if (o->kind != COUNTER || req->total != 8) return -22;
        transfer(req, 0, 0, &value, sizeof value);
        if (value == UINT64_MAX) return -22;
        if (value >= UINT64_MAX - o->value) return -11;
        o->value += value;
        refresh(o, IN);
        return 8;
    }
    if (o->kind == TIMER) watch_timer(o, s);
    if (!o->value) return -11;
    value = o->semaphore ? 1 : o->value;
    transfer(req, 1, 0, &value, sizeof value);
    o->value -= value;
    refresh(o, OUT | (!o->value ? IN : 0));
    return 8;
}

static long io_wait(const word *r, thread_range valid, int fd, struct object *o) {
    int receive = r[8] == 63 || r[8] == 65 || r[8] == 207;
    int force = 0;
    if (r[8] == 206 || r[8] == 207) {
        if (o->kind != PEER && o->kind != DISPLAY) return -107;
        if (r[4] || (r[3] & ~(receive ? 0x40ul : 0x4040ul))) return -95;
        force = !!(r[3] & 0x40);
    }
    struct request req;
    if (r[8] == 65 || r[8] == 66) {
        long rc = vectors(&req, valid, r[1], r[2]);
        if (rc) return rc;
        if (!req.count) return 0;
    } else {
        if (r[2] > INT_MAX) return -22;
        req.count = 1;
        req.total = r[2];
        req.vec[0] = (struct iovec){(void *)r[1], r[2]};
    }
    word token = slots[fd - FIRST].generation;
    for (;;) {
        if (slots[fd - FIRST].generation != token) return -9;
        if (!accessible(&req, valid, receive)) return -14;
        signal_pending();
        struct survey s = {.until = UINT64_MAX};
        long rc = io_once(o, &req, receive, &s);
        if (rc != -11 || force || (o->flags & NB)) return rc;
        rc = wait_survey(&s);
        if (rc) return rc;
    }
}

#include "events_wayland.h"
#include "events_local.h"

static long descriptor_call(const word *r, thread_range valid, int fd, struct object *o) {
    if (!o) return -9;
#ifdef LINXNU_DESKTOP_COMMANDS
    if (o->kind == UNLINKING && r[8] != 57) {
        if (r[8] != 46 || !wayland_pipe_client() || !session_shm_detached((int)o->identity)) return -95;
        if (!r[1]) return 0;
        if (r[1] > MAX_BUFFER) return -27;
        if (r[1] > BACKING_LIMIT - backing_bytes) return -12;
        long status = acquire_pool(o, r[1], NULL);
        if (status) return status;
        session_shm_close((int)o->identity);
        o->kind = SHARED;
        o->identity = slots[fd - FIRST].generation;
        o->seals |= 1;
        return 0;
    }
#endif
    switch (r[8]) {
    case 21: return epoll_control(r, valid, o);
    case 22: case 441: return epoll_wait_for(r, valid, fd, o);
    case 23: return duplicate(o, FIRST, 0);
    case 24: {
        int dest = (int)r[1];
        if (fd == dest || (r[2] & ~(word)CE)) return -22;
#ifdef LINXNU_DESKTOP_COMMANDS
        if (o->domain && !o->flags && r[1] < SESSION_MAX)
            return session_tcp_duplicate(o->handle, dest, !!r[2]);
        if (o->native_pipe && !o->imported && !o->flags && r[1] < SESSION_MAX)
            return session_pipe_duplicate(o->handle, dest, !!r[2]);
#endif
        if (!in_range(dest)) return -9;
        if (lookup(dest)) release(dest);
        return install(dest, o, (int)r[2]);
    }
    case 25: return control(r, fd, o);
    case 29: {
        int value;
#ifdef LINXNU_DESKTOP_COMMANDS
        if (o->kind == MASTER && r[1] != 0x5421) return master_ioctl(o, r, valid);
        if (o->domain && r[1] == 0x541b) {
            if (!valid(r[2], sizeof value, 1)) return -14;
            if (ioctl(o->handle, FIONREAD, &value)) return failure(errno);
            memcpy((void *)r[2], &value, sizeof value);
            return 0;
        }
#endif
        if (r[1] != 0x5421) return -25;
        if (!valid(r[2], sizeof value, 0)) return -14;
        memcpy(&value, (void *)r[2], sizeof value);
        o->flags = value ? NB : 0;
        notify();
        return 0;
    }
    case 79: case 80: case 291:
        if (o->kind == LOCKFILE || local_socket(o)) return local_stat(r, valid, o);
        return backing_call(r, valid, o);
    case 46: case 47: case 62: case 67: case 68:
        return backing_call(r, valid, o);
    case 32: return file_lock(r, fd, o);
    case 200: case 201: case 202: case 203: case 204: case 205: case 206: case 207:
    case 208: case 209: case 210: case 242: return local_call(r, valid, fd, o);
    case 211: case 212: return message_call(r, valid, fd, o);
    case 57: release(fd); return 0;
    case 63: case 64: case 65: case 66: return io_wait(r, valid, fd, o);
    case 86: case 87: return timer(r, valid, o);
    default: return -95;
    }
}

int desktop_events_call(const word *r, thread_range valid, long *result) {
    int fd = (int)r[0];
#ifdef LINXNU_DESKTOP_COMMANDS
    if (r[8] == 261 && (!r[0] || r[0] == (word)getpid()) && r[1] == 7) {
        const word limit[2] = {LIMIT, LIMIT};
        if ((r[2] && !valid(r[2], sizeof limit, 0)) || (r[3] && !valid(r[3], sizeof limit, 1)))
            *result = -14;
        else if (r[2] && memcmp((void *)r[2], limit, sizeof limit)) *result = -1;
        else {
            if (r[3]) memcpy((void *)r[3], limit, sizeof limit);
            *result = 0;
        }
        return 1;
    }
    if (r[8] >= 200 && r[8] <= 210 && fd >= 0 && fd < SESSION_MAX) {
        int host = session_tcp_handle(fd);
        if (host >= 0) {
            *result = redirected_tcp(r, valid, fd, host);
            return 1;
        }
    }
#endif
    if ((r[8] == 35 || r[8] == 56 || r[8] == 79 || r[8] == 291 || r[8] == 48 || r[8] == 439) &&
        !in_range(fd) && local_path(r, valid, result)) return 1;
    switch (r[8]) {
    case 198: case 199: *result = local_create(r, valid); break;
    case 19:
        if (r[1] & ~(word)(NB | CE | 1)) *result = -22;
        else {
            *result = create(COUNTER, (int)r[1], -1);
            if (*result >= 0) {
                struct object *o = lookup((int)*result);
                o->semaphore = r[1] & 1;
                o->value = (uint32_t)r[0];
            }
        }
        break;
    case 20:
        *result = (r[0] & ~(word)CE) ? -22 : create(QUEUE, fd, -1);
        break;
    case 59:
#ifdef LINXNU_DESKTOP_COMMANDS
        if (!(r[1] & ~(word)CE) && !wayland_pipe_client()) return 0;
#endif
        *result = pipe_create(r, valid);
        break;
    case 279:
        if (!connected) return 0;
        *result = backing_create(r, valid);
        break;
    case 215: case 216: case 226: return backing_change(r, result);
    case 222:
        if (r[3] == 0x32) return backing_change(r, result);
        if ((r[3] & 32) || !in_range((int)r[4])) return 0;
        *result = backing_map(r, lookup((int)r[4]));
        break;
    case 73: return poll_many(r, valid, result);
#ifdef LINXNU_DESKTOP_COMMANDS
    case 72: *result = select_many(r, valid); break;
    case 269: {
        struct object *o = lookup(fd);
        if (!o || !o->resolver) return 0;
        *result = name_batch(r, valid, fd, o);
        break;
    }
#endif
    case 74: *result = signal_fd(r, valid); break;
    case 85:
        if ((fd != 0 && fd != 1) || (r[1] & ~(word)(CE | NB))) *result = -22;
        else {
            *result = create(TIMER, (int)r[1], -1);
            if (*result >= 0) lookup((int)*result)->monotonic = fd;
        }
        break;
    case 129: *result = signal_self(r); break;
    case 200: case 201: case 202: case 203: case 204: case 205: case 206: case 207:
    case 208: case 209: case 210: case 242:
    case 21: case 22: case 86: case 87: case 441:
        *result = descriptor_call(r, valid, fd, lookup(fd));
        break;
    case 23: case 24: case 25: case 29: case 32: case 57:
    case 46: case 47: case 62: case 67: case 68: case 79: case 80: case 291:
    case 211: case 212:
    case 63: case 64: case 65: case 66:
        if (!in_range(fd)) return 0;
        *result = descriptor_call(r, valid, fd, lookup(fd));
        break;
    default: return 0;
    }
    return 1;
}
