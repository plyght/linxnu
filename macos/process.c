#if defined(__linux__) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif
#include "session.h"
#ifdef LINXNU_DESKTOP_COMMANDS
#include "events.h"
#include <stdatomic.h>
#include <sys/ioctl.h>
#include <sys/select.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <termios.h>
#if defined(LINXNU_CLIENT_EGL) || defined(LINXNU_SPAWN)
#include "../wayland/server.h"
#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif
#endif
#endif
#ifdef LINXNU_THREADS
#include "../threads/runtime.h"
#endif
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

enum { CWD = -100, CLOSE_EXEC = 02000000, LINUX_NONBLOCK = 04000 };
enum { EXTERNAL = 1, PIPE_END = 2, TERMINAL = 3, SLAVE = 4, TCP_STREAM = 5, PIPE_STREAM = 6 };
struct handle {
    int fd, local, cloexec, monitor;
};
static int channel;
static pid_t terminal_session;
static int suspended_parent = -1;
static slot suspended_error;
static range_fn valid;
static struct packet packet;
static struct launch next;
static struct handle files[SESSION_MAX];
static struct action { slot fn, flags, restorer, mask; } child_action;
static slot signal_mask;
#ifdef LINXNU_DESKTOP_COMMANDS
static struct action terminal_actions[SIGWINCH + 1];
static struct session_child_change reaped;
static pid_t announced;
static int watching;
static int terminal_client;
static atomic_uint terminal_pending;
enum { RESIZE_BIT = 1u << (SIGWINCH - 1) };
_Static_assert(ATOMIC_INT_LOCK_FREE == 2, "terminal notification");
_Static_assert(SIGHUP == 1 && SIGINT == 2 && SIGQUIT == 3 && SIGALRM == 14 && SIGTERM == 15 && SIGWINCH == 28,
               "terminal signal numbers");

static int terminal_native(slot number) {
    return number == SIGALRM || (terminal_client && (number == SIGHUP || number == SIGINT ||
           number == SIGQUIT || number == SIGTERM || number == SIGWINCH));
}

static void terminal_signal(int number) {
    atomic_fetch_or_explicit(&terminal_pending, 1u << (number - 1), memory_order_relaxed);
}

static int raw_terminal_input(int fd) {
    struct termios mode;
    return terminal_client && terminal_actions[SIGWINCH].fn > 1 && !thread_concurrent() &&
           fd >= 0 && fd < FD_SETSIZE && !tcgetattr(fd, &mode) && !(mode.c_lflag & ICANON) &&
           mode.c_cc[VMIN] == 1 && !mode.c_cc[VTIME] && !(fcntl(fd, F_GETFL) & O_NONBLOCK);
}

int session_terminal_pending(slot mask, slot nr) {
    unsigned bits = atomic_load_explicit(&terminal_pending, memory_order_relaxed) & ~(unsigned)mask;
    if ((bits & RESIZE_BIT) && nr != 63 && nr != 65 && nr != 72 && nr != 73 &&
        files[0].local == TERMINAL && raw_terminal_input(files[0].fd)) bits &= ~RESIZE_BIT;
    while (bits) {
        int bit = __builtin_ctz(bits);
        unsigned one = 1u << bit;
        bits &= ~one;
        if ((atomic_fetch_and_explicit(&terminal_pending, ~one, memory_order_relaxed) & one) &&
            terminal_actions[bit + 1].fn > 1) return bit + 1;
    }
    return 0;
}

static int terminal_disposition(int number, slot fn) {
    struct sigaction sa = {0};
    sa.sa_handler = fn > 1 ? terminal_signal : fn ? SIG_IGN : SIG_DFL;
    sigemptyset(&sa.sa_mask);
    if (sigaction(number, &sa, NULL)) return 0;
    if (fn <= 1) atomic_fetch_and(&terminal_pending, ~(1u << (number - 1)));
    return 1;
}
#endif
#ifdef BUNDLE
static slot app_begin, app_end;
void session_code(slot begin, slot end) {
    app_begin = begin;
    app_end = end;
}
#else
extern unsigned char app_begin[] __asm__("_app_code_begin");
extern unsigned char app_end[] __asm__("_app_code_end");
#endif

static int status_flags(int kind) {
    return kind == PIPE_END || kind == TERMINAL || kind == SLAVE;
}

static long error_code(void) {
    switch (errno) {
    case EINTR: return -4;
    case ECHILD: return -10;
    case EBADF: return -9;
    case EAGAIN: return -11;
    case EINVAL: return -22;
    case EMFILE: return -24;
    case EPIPE: return -32;
    case ENOMEM: return -12;
    case ENOSPC: return -28;
    case ECONNRESET: return -104;
    case ENOTCONN: return -107;
    case ESHUTDOWN: return -108;
    case ETIMEDOUT: return -110;
    case ECONNREFUSED: return -111;
    default: return -5;
    }
}

static long rpc(slot nr, slot a, slot b, slot c, slot length) {
    packet.nr = nr;
    packet.arg[0] = a;
    packet.arg[1] = b;
    packet.arg[2] = c;
    packet.size = length;
    return session_exchange(channel, &packet, -1);
}

#ifdef LINXNU_DESKTOP_COMMANDS
int session_shm_detached(int fd) {
    uint32_t info[32];
    if (rpc(80, fd, 0, 0, 0) || packet.size != sizeof info) return 0;
    memcpy(info, packet.bytes, sizeof info);
    if ((info[4] & 0170077) != 0100000 || info[5] || info[12] || info[13]) return 0;
    slot filesystem;
    if (rpc(44, fd, 0, 0, 0) || packet.size != 120) return 0;
    memcpy(&filesystem, packet.bytes, sizeof filesystem);
    return filesystem == 0x858458f6;
}

void session_shm_close(int fd) {
    rpc(57, fd, 0, 0, 0);
}
#endif

static int allocated(slot i) {
    return i < SESSION_MAX && files[i].fd >= 0;
}

#ifdef LINXNU_DESKTOP_COMMANDS
long session_wal_map(const slot *r) {
    if (r[0] || r[1] != SESSION_WAL_BYTES || (r[2] != 1 && r[2] != 3) || r[3] != SESSION_WAL_MAP ||
        r[5] % SESSION_WAL_BYTES || r[5] / SESSION_WAL_BYTES >= SESSION_WAL_REGIONS) return -22;
    if (!allocated(r[4]) || files[r[4]].local || files[r[4]].monitor) return -9;
    int host;
    long rc = session_wal_region(channel, files[r[4]].fd, r[5], r[2], &host);
    return rc < 0 ? rc : desktop_wal_map(host, r[2]);
}
#endif

static int free_slot(slot min) {
    for (slot i = min; i < SESSION_MAX; ++i)
        if (!allocated(i)) return (int)i;
    return -24;
}

static long release(slot i) {
    if (!allocated(i)) return -9;
    struct handle h = files[i];
    files[i] = (struct handle){.fd = -1};
#ifdef LINXNU_DESKTOP_COMMANDS
    desktop_session_close((int)i);
#endif
    if (h.monitor) {
#ifdef LINXNU_THREADS
        thread_interrupt_io(h.monitor - 1);
#endif
        close(h.monitor - 1);
    }
    if (h.local) {
#ifdef LINXNU_THREADS
        thread_interrupt_io(h.fd);
#endif
        return close(h.fd) ? error_code() : 0;
    }
    return rpc(57, h.fd, 0, 0, 0);
}

#ifdef LINXNU_DESKTOP_COMMANDS
static long interval_timer(const slot *r) {
    if (r[0] != 0) return r[0] > 2 ? -22 : -38;
    int setting = r[8] == 103;
    slot previous = r[setting ? 2 : 1];
    long fields[4];
    if ((!setting || previous) && !valid(previous, sizeof fields, 1)) return -14;
    struct itimerval next_timer = {0}, old_timer = {0};
    if (setting && r[1]) {
        if (!valid(r[1], sizeof fields, 0)) return -14;
        memcpy(fields, (void *)r[1], sizeof fields);
        if (fields[0] < 0 || fields[2] < 0 || (slot)fields[1] >= 1000000 || (slot)fields[3] >= 1000000)
            return -22;
        next_timer.it_interval = (struct timeval){fields[0], (suseconds_t)fields[1]};
        next_timer.it_value = (struct timeval){fields[2], (suseconds_t)fields[3]};
    }
    if (setting ? setitimer(ITIMER_REAL, &next_timer, &old_timer) : getitimer(ITIMER_REAL, &old_timer))
        return error_code();
    if (previous) {
        fields[0] = old_timer.it_interval.tv_sec;
        fields[1] = old_timer.it_interval.tv_usec;
        fields[2] = old_timer.it_value.tv_sec;
        fields[3] = old_timer.it_value.tv_usec;
        memcpy((void *)previous, fields, sizeof fields);
    }
    return 0;
}

static int connected_tcp(int fd) {
    struct sockaddr_storage peer;
    socklen_t size = sizeof peer;
    if (getpeername(fd, (struct sockaddr *)&peer, &size) ||
        (peer.ss_family != AF_INET && peer.ss_family != AF_INET6)) return 0;
    int kind, flags = fcntl(fd, F_GETFL);
    size = sizeof kind;
    return flags >= 0 && (flags & O_NONBLOCK) &&
           !getsockopt(fd, SOL_SOCKET, SO_TYPE, &kind, &size) && kind == SOCK_STREAM;
}

int session_tcp_handle(int fd) {
    return allocated(fd) && files[fd].local == TCP_STREAM ? files[fd].fd : -1;
}

static long stream_duplicate(int host, int dest, int cloexec, int kind) {
    if (channel < 3 || dest < 0 || dest >= SESSION_MAX) return -9;
    int copy = fcntl(host, F_DUPFD_CLOEXEC, 3);
    if (copy < 0) return error_code();
    if (allocated(dest)) release(dest);
    files[dest] = (struct handle){copy, kind, cloexec, 0};
    return dest;
}

long session_tcp_duplicate(int host, int dest, int cloexec) {
    return connected_tcp(host) ? stream_duplicate(host, dest, cloexec, TCP_STREAM) : -9;
}

long session_pipe_duplicate(int host, int dest, int cloexec) {
    int flags = fcntl(host, F_GETFL);
    struct stat info;
    if (flags < 0 || !(flags & O_NONBLOCK) || fstat(host, &info) || !S_ISFIFO(info.st_mode)) return -9;
    return stream_duplicate(host, dest, cloexec, PIPE_STREAM);
}
#endif

static long duplicate(slot src, slot dst, int exact, int cloexec) {
    if (dst >= SESSION_MAX) return exact ? -9 : -22;
    int pos = exact ? (int)dst : free_slot(dst);
    if (pos < 0) return pos;
    struct handle h = files[src];
    long fd = h.local ? dup(h.fd) : rpc(23, h.fd, 0, 0, 0);
    if (fd < 0) return h.local ? error_code() : fd;
    int monitor = 0;
    if (h.monitor) {
        monitor = fcntl(h.monitor - 1, F_DUPFD_CLOEXEC, 3) + 1;
        if (!monitor) {
            long error = error_code();
            rpc(57, fd, 0, 0, 0);
            return error;
        }
    }
    if (allocated(pos)) release(pos);
    files[pos] = (struct handle){(int)fd, h.local, cloexec, monitor};
#ifdef LINXNU_DESKTOP_COMMANDS
    if (h.local || h.monitor) desktop_session_duplicate((int)src, pos);
#endif
    return pos;
}

static int capture_string(slot src, char *dst, size_t limit) {
    for (size_t i = 0; i < limit; ++i) {
        if (src + i < src || !valid(src + i, 1, 0)) return -14;
        dst[i] = *(const char *)(src + i);
        if (!dst[i]) return (int)i + 1;
    }
    return -36;
}

static int pack(const char *s, int env) {
    size_t len = strlen(s) + 1;
    unsigned index = next.argc + next.envc;
    if (index >= SESSION_ARGS || len > SESSION_BYTES - next.used) return -7;
    next.offsets[index] = next.used;
    memcpy(next.data + next.used, s, len);
    next.used += len;
    if (env) ++next.envc;
    else ++next.argc;
    return 0;
}

static int capture_vector(slot addr, int env) {
    if (!addr) return env ? 0 : -22;
    int replace = !env && next.argc;
    for (unsigned i = 0; i <= SESSION_ARGS; ++i) {
        slot p, pos = addr + i * sizeof p;
        if (pos < addr || !valid(pos, sizeof p, 0)) return -14;
        memcpy(&p, (void *)pos, sizeof p);
        if (!p) return !env && !i ? -22 : 0;
        unsigned index = next.argc + next.envc;
        if (index >= SESSION_ARGS) return -7;
        int n = capture_string(p, next.data + next.used, SESSION_BYTES - next.used);
        if (n < 0) return n == -36 ? -7 : n;
        if (replace && !i) continue;
        next.offsets[index] = next.used;
        next.used += n;
        if (env) ++next.envc;
        else ++next.argc;
    }
    return -7;
}

#if (defined(LINXNU_CLIENT_EGL) || defined(LINXNU_SPAWN)) && defined(LINXNU_DESKTOP_COMMANDS)
static struct client_state {
    unsigned version;
    pid_t pid, terminal;
    int root, requests, broker, services, lifetime[2];
    slot mask, inherited;
    struct action child;
    struct handle descriptors[SESSION_MAX];
    slot program;
    unsigned argc, envc;
#ifdef LINXNU_SPAWN
    unsigned count;
    struct session_spawn_action actions[SESSION_MAX];
#endif
    char data[SESSION_BYTES + 1];
} client;

#ifdef __APPLE__
static char executable[PATH_MAX];
static struct stat identity;
#else
static char executable[] = "/proc/self/exe";
#endif

int session_executable(void) {
#ifdef __APPLE__
    char path[PATH_MAX];
    uint32_t length = sizeof path;
    if (_NSGetExecutablePath(path, &length) || !realpath(path, executable) ||
        stat(executable, &identity) || !S_ISREG(identity.st_mode)) return 0;
#endif
    return getuid() == geteuid() && getgid() == getegid();
}

static int client_descriptors(int restore) {
    int fds[SESSION_MAX + 4];
    int count = 0;
    if (client.root < 3 || !lx_unnamed_socket(client.root, SOCK_STREAM)) return 0;
    fds[count++] = client.root;
    if (client.requests >= 0) {
        if (client.broker <= 0 || (client.services != SESSION_BUS &&
            (client.services & ~SESSION_TCP) != (SESSION_BUS | SESSION_NIRI | SESSION_WAYLAND)) ||
            !lx_unnamed_socket(client.requests, SOCK_DGRAM)) return 0;
        fds[count++] = client.requests;
    } else if (client.requests != -1 || client.broker || client.services) return 0;
    for (int i = 0; i < 2; ++i) {
        if (client.lifetime[i] < -1) return 0;
        if (client.lifetime[i] >= 0) fds[count++] = client.lifetime[i];
    }
    for (int i = 0; i < SESSION_MAX; ++i) {
        struct handle h = client.descriptors[i];
        if (h.fd == -1) {
            if (h.monitor) return 0;
            continue;
        }
        if (h.fd < 0 || h.local < 0 || h.local > TCP_STREAM ||
            (h.cloexec && (client.version != 3 || h.cloexec != 1))) return 0;
        if (h.local == TCP_STREAM && (!(client.services & SESSION_TCP) || !connected_tcp(h.fd))) return 0;
        if (h.monitor) {
            if (h.local || h.monitor < 4 || !lx_unnamed_socket(h.monitor - 1, SOCK_STREAM)) return 0;
            fds[count++] = h.monitor - 1;
        }
        if (h.local) fds[count++] = h.fd;
        else if (h.fd >= SESSION_MAX) return 0;
    }
    for (int i = 0; i < count; ++i) {
        if (fds[i] < 3) return 0;
        for (int j = 0; j < i; ++j) if (fds[j] == fds[i]) return 0;
        if (fcntl(fds[i], F_SETFD, restore ? FD_CLOEXEC : 0)) return 0;
    }
    return 1;
}

int session_reexec(int requests, int broker, int services) {
    if (suspended_parent >= 0 || next.program >= bundle_count || !bundle_egl[next.program] ||
        next.used > SESSION_BYTES || getenv("LINXNU_SAMPLE_FD") || getenv("LINXNU_SAMPLE_GPT")) return 125;
#ifdef __APPLE__
    struct stat current;
    if (stat(executable, &current) || current.st_dev != identity.st_dev ||
        current.st_ino != identity.st_ino) return 125;
#endif
    client.version = 2;
    client.pid = getpid();
    client.terminal = terminal_session;
    client.root = channel;
    client.requests = requests;
    client.broker = broker;
    client.services = services;
    client.mask = signal_mask;
    client.child = child_action;
    client.program = next.program;
    client.argc = next.argc;
    client.envc = next.envc;
    thread_exec_mask(&client.inherited, 0);
    desktop_terminal_exec(client.lifetime, 0);
    memcpy(client.descriptors, files, sizeof files);
    memcpy(client.data, next.data, next.used);
    int pair[2];
    if (!client_descriptors(0) || socketpair(AF_UNIX, SOCK_STREAM, 0, pair)) return 125;
    size_t length = offsetof(struct client_state, data) + next.used;
    int capacity = (int)(2 * length);
    char input[16], output[16];
    snprintf(input, sizeof input, "%d", pair[0]);
    snprintf(output, sizeof output, "%d", pair[1]);
    char *const args[] = {executable, "--resume-client", input, output, NULL};
    if (!setsockopt(pair[0], SOL_SOCKET, SO_RCVBUF, &capacity, sizeof capacity) &&
        !setsockopt(pair[1], SOL_SOCKET, SO_SNDBUF, &capacity, sizeof capacity) &&
        !fcntl(pair[1], F_SETFL, O_NONBLOCK) &&
        send(pair[1], &client, length, MSG_DONTWAIT) == (ssize_t)length)
        execv(executable, args);
    close(pair[0]);
    close(pair[1]);
    return 125;
}

static int self_peer(int fd) {
#ifdef __APPLE__
    pid_t peer;
    socklen_t size = sizeof peer;
    return !getsockopt(fd, SOL_LOCAL, LOCAL_PEERPID, &peer, &size) &&
           size == sizeof peer && peer == getpid();
#else
    struct ucred peer;
    socklen_t size = sizeof peer;
    return !getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &peer, &size) &&
           size == sizeof peer && peer.pid == getpid() && peer.uid == getuid();
#endif
}

static int restore_client(size_t length, range_fn check, int *requests, int *broker, int *services, int worker) {
    size_t header = offsetof(struct client_state, data);
    if (length <= header || length > header + SESSION_BYTES || client.version != (worker ? 3u : 2u) ||
        client.pid != getpid() || (client.terminal && client.terminal != getsid(0)) ||
        client.program >= bundle_count || (!worker && !bundle_egl[client.program]) || client.child.fn > 1 ||
        !client.argc || client.argc > SESSION_ARGS || client.envc > SESSION_ARGS - client.argc) return -1;
    size_t used = length - header;
    next.program = client.program;
    for (unsigned i = 0; i < client.argc + client.envc; ++i) {
        const char *s = client.data + next.used;
        if (!memchr(s, 0, used - next.used) || pack(s, i >= client.argc)) return -1;
    }
    if (next.used != used || !client_descriptors(1)) return -1;
    memcpy(files, client.descriptors, sizeof files);
    desktop_terminal_exec(client.lifetime, 1);
    thread_exec_mask(&client.inherited, 1);
    terminal_session = client.terminal;
    terminal_client = terminal_session && next.program != 0;
    child_action = client.child;
    signal_mask = client.mask;
    valid = check;
    *requests = client.requests;
    *broker = client.broker;
    *services = client.services;
    channel = client.root;
    if (!worker) memset(&client, 0, sizeof client);
    return channel;
}

int session_resume(int input, int output, range_fn check, int *requests, int *broker, int *services) {
    if (input < 3 || output < 3 || input == output || !self_peer(input) || !self_peer(output)) return -1;
    close(output);
    size_t length = 0;
    while (length < sizeof client) {
        ssize_t n = recv(input, (char *)&client + length, sizeof client - length, MSG_DONTWAIT);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) return -1;
        if (!n) break;
        length += (size_t)n;
    }
    close(input);
    return restore_client(length, check, requests, broker, services, 0);
}

#ifdef LINXNU_SPAWN
static int worker_requests = -1, worker_broker, worker_services;

void session_worker_services(int requests, int broker, int services) {
    worker_requests = requests;
    worker_broker = broker;
    worker_services = services;
}

static long apply_actions(void) {
    if (client.count > SESSION_MAX) return -22;
    for (unsigned i = 0; i < client.count; ++i) {
        int fd = client.actions[i].fd, target = client.actions[i].target;
        if (fd < 0 || fd >= SESSION_MAX || target < -1 || target >= SESSION_MAX) return -9;
        if (target < 0) {
            if (allocated(fd)) release(fd);
        } else if (!allocated(fd)) return -9;
        else if (fd == target) files[fd].cloexec = 0;
        else {
            long rc = duplicate(fd, target, 1, 0);
            if (rc < 0) return rc;
        }
    }
    for (int i = 0; i < SESSION_MAX; ++i)
        if (allocated(i) && files[i].cloexec) release(i);
    return 0;
}

int session_accept_worker(int input, range_fn check, int *requests, int *broker, int *services) {
    size_t length;
    if (!session_worker_parent(input) || session_transfer(input, &length, sizeof length, 0) ||
        length <= offsetof(struct client_state, data) || length >= sizeof client ||
        session_transfer(input, &client, length, 0)) return -1;
    int root = restore_client(length, check, requests, broker, services, 1);
    long status = root < 0 ? -5 : apply_actions();
    if (session_worker_send(input, &status, sizeof status)) status = -5;
    unsigned char accepted;
    if (!status && (session_transfer(input, &accepted, sizeof accepted, 0) || accepted != 1)) status = -5;
    close(input);
    memset(&client, 0, sizeof client);
    return status ? -1 : root;
}
#endif
#endif

static void release_parent(int error) {
    if (suspended_parent < 0) return;
    if (suspended_error) {
        ssize_t n;
        do n = write(suspended_parent, &error, sizeof error); while (n < 0 && errno == EINTR);
        suspended_error = 0;
    }
    close(suspended_parent);
    suspended_parent = -1;
}

#ifdef LINXNU_DESKTOP_COMMANDS
void session_spawn_exit(long status) {
    if (!suspended_error) return;
    int error = 0;
    if (status == 127 && valid(suspended_error, sizeof error, 0))
        memcpy(&error, (const void *)suspended_error, sizeof error);
    release_parent(error > 0 && error <= 4095 ? error : 5);
}
#endif

static long prepare_command(const slot *r) {
    int len = capture_string(r[0], (char *)packet.bytes, SESSION_PATH);
    if (len < 0) return len;
    next.argc = next.envc = next.used = 0;
    long rc = rpc(221, CWD, 0, 0, len);
#ifdef BUNDLE
    if (rc < 0) return rc;
    if ((slot)rc >= bundle_count) return -8;
    unsigned doc_args = 0;
    if (packet.size) {
        struct script_command command;
        if (packet.size != sizeof command) return -8;
        memcpy(&command, packet.bytes, sizeof command);
        if (!memchr(command.interpreter, 0, sizeof command.interpreter) ||
            !memchr(command.argument, 0, sizeof command.argument) ||
            !memchr(command.path, 0, sizeof command.path)) return -8;
        if (pack(command.interpreter, 0) || (command.argument[0] && pack(command.argument, 0)) ||
            pack(command.path, 0)) return -7;
        if (!strcmp(command.interpreter, SESSION_PYTHON) && !strcmp(command.path, SESSION_PYDOC))
            doc_args = next.argc;
    }
    next.program = (slot)rc;
#else
    if (rc) return rc;
#endif
    int error = capture_vector(r[1], 0);
    if (error) return error;
    error = capture_vector(r[2], 1);
    if (error) return error;
#ifdef BUNDLE
    if (doc_args) {
        for (unsigned i = doc_args; i < next.argc; ++i)
            if (strchr(next.data + next.offsets[i], '/')) return -13;
        const char directory[] = "/usr/lib/python3.14";
        memcpy(packet.bytes, directory, sizeof directory);
        long status = rpc(49, CWD, 0, 0, sizeof directory);
        if (status) return status;
    }
#endif
    return 0;
}

static long execute(const slot *r) {
    long rc = prepare_command(r);
    if (rc) return rc;
    for (int i = 0; i < SESSION_MAX; ++i)
        if (allocated(i) && files[i].cloexec) release(i);
    if (child_action.fn != 1) child_action = (struct action){0};
#ifdef LINXNU_DESKTOP_COMMANDS
    reaped = (struct session_child_change){0};
    announced = 0;
    for (int i = 1; i <= SIGWINCH; ++i) {
        if (terminal_native(i) && terminal_actions[i].fn == 1) continue;
        if (terminal_native(i) && terminal_actions[i].fn > 1 && !terminal_disposition(i, 0)) _exit(125);
        terminal_actions[i] = (struct action){0};
    }
    terminal_client = terminal_session && next.program != 0;
#endif
    release_parent(0);
    return LONG_MIN;
}

static int child_channel(void) {
    int pair[2];
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, pair)) return error_code();
    packet.nr = 220;
    packet.size = 0;
    long result = session_exchange(channel, &packet, pair[0]);
    close(pair[0]);
    if (result) {
        close(pair[1]);
        return result;
    }
    return pair[1];
}

#ifdef LINXNU_SPAWN
static long start_worker(const struct session_spawn_args *description, int root) {
#ifdef __APPLE__
    struct stat current;
    if (stat(executable, &current) || current.st_dev != identity.st_dev ||
        current.st_ino != identity.st_ino) return -5;
#endif
    int group = -1;
    if (description->flags & SESSION_SPAWN_SETPGROUP) {
        group = description->pgroup;
        if (!terminal_session || (group && getsid(group) != terminal_session)) return -1;
    }
    int *descriptors[SESSION_MAX + 5];
    int count = 0;
    client.version = 3;
    client.terminal = terminal_session;
    client.root = root;
    client.requests = worker_requests;
    client.broker = worker_broker;
    client.services = worker_services;
    client.lifetime[0] = client.lifetime[1] = -1;
    client.mask = client.inherited = description->sigmask;
    if (child_action.fn == 1 && !(description->sigdefault & (1ul << 16))) client.child.fn = 1;
    client.program = next.program;
    client.argc = next.argc;
    client.envc = next.envc;
    client.count = description->count;
    memcpy(client.actions, description->actions, client.count * sizeof *client.actions);
    memcpy(client.data, next.data, next.used);
    memcpy(client.descriptors, files, sizeof files);
    descriptors[count++] = &client.root;
    if (client.requests >= 0) descriptors[count++] = &client.requests;
    for (int i = 0; i < SESSION_MAX; ++i) {
        struct handle *h = &client.descriptors[i];
        if (h->fd < 0) continue;
        if (h->local) {
            if (h->monitor || h->local > TCP_STREAM) return -38;
            descriptors[count++] = &h->fd;
        } else if (h->monitor) {
            --h->monitor;
            descriptors[count++] = &h->monitor;
        }
    }
    int control;
    long pid = session_worker(executable, descriptors, count, group, &control);
    if (pid <= 0) return pid;
    client.pid = (pid_t)pid;
    for (int i = 0; i < SESSION_MAX; ++i)
        if (files[i].monitor) ++client.descriptors[i].monitor;
    size_t size = offsetof(struct client_state, data) + next.used;
    long status;
    if (session_worker_send(control, &size, sizeof size) || session_worker_send(control, &client, size) ||
        session_transfer(control, &status, sizeof status, 0) || status > 0 || status < -4095) status = -5;
    unsigned char accepted = 1;
    if (!status && session_worker_send(control, &accepted, sizeof accepted)) status = -5;
    close(control);
    if (status) {
        while (waitpid((pid_t)pid, NULL, 0) < 0 && errno == EINTR) {}
        return status;
    }
    watching = 1;
    return pid;
}

long session_spawn_parallel(slot args) {
    if (suspended_parent >= 0 || desktop_terminal_active()) return -11;
    struct session_spawn_args description;
    long rc = session_parse_spawn(args, valid, &description);
    if (rc) return rc;
    int root = child_channel();
    if (root < 0) return root;
    int parent = channel;
    static struct launch saved;
    saved = next;
    channel = root;
    slot r[] = {description.path, description.argv, description.envp};
    rc = prepare_command(r);
    if (!rc) rc = start_worker(&description, root);
    memset(&client, 0, sizeof client);
    channel = parent;
    next = saved;
    memset(&saved, 0, sizeof saved);
    close(root);
    return rc;
}
#endif

static long clone_process(const slot *r, slot spawn_error) {
    if (suspended_error) return -11;
#ifdef LINXNU_VIM
    if (lx_vim_timer_active()) return -11;
#endif
#if defined(LINXNU_CLIENT_EGL) && defined(LINXNU_DESKTOP_COMMANDS)
    if (session_graphics) return -11;
#endif
    int child_tid = r[0] == 0x1200011;
    enum { SERVICE_SAVED = 688, GATE_SAVED = 16 };
    int vfork_stack = r[0] == 0x4111 && r[1] == (slot)r + SERVICE_SAVED + GATE_SAVED;
    if ((r[1] && !vfork_stack) || (r[0] != 17 && r[0] != 0x4111 && !child_tid)) return -38;
    if (child_tid && (!valid(r[4], sizeof(int), 1) || r[4] % sizeof(int))) return -14;
    int root = child_channel();
    if (root < 0) return root;
    long result;
    int barrier[2] = {-1, -1};
    if (r[0] == 0x4111 && pipe(barrier)) {
        result = error_code();
        close(root);
        return result;
    }
    pid_t pid = fork();
#ifdef LINXNU_DESKTOP_COMMANDS
    if (pid > 0) watching = 1;
    if (!pid) {
        reaped = (struct session_child_change){0};
        announced = watching = 0;
    }
    if (pid >= 0) desktop_terminal_fork(pid);
#endif
    if (!pid) {
        int reset = terminal_session != 0;
#ifdef LINXNU_DESKTOP_COMMANDS
        atomic_store(&terminal_pending, 0);
        if (terminal_client) reset = 0;
#endif
        if (reset && signal(SIGINT, SIG_DFL) == SIG_ERR) _exit(125);
        if (suspended_parent >= 0) close(suspended_parent);
        if (barrier[0] >= 0) close(barrier[0]);
        suspended_parent = barrier[1];
        suspended_error = spawn_error;
        close(channel);
        channel = root;
        if (child_tid) {
            int tid = getpid();
            memcpy((void *)r[4], &tid, sizeof tid);
        }
        return 0;
    }
    result = pid < 0 ? error_code() : pid;
    close(root);
    if (barrier[1] >= 0) {
        close(barrier[1]);
        int error = 0;
        ssize_t n;
        do n = read(barrier[0], &error, sizeof error); while (n < 0 && errno == EINTR);
        close(barrier[0]);
        if (pid > 0 && spawn_error && (n != sizeof error || error)) {
            pid_t reaped_pid;
            do reaped_pid = waitpid(pid, NULL, 0); while (reaped_pid < 0 && errno == EINTR);
            return n == sizeof error && error > 0 && error <= 4095 && reaped_pid == pid ? -error : -5;
        }
    }
    return result;
}

#ifdef LINXNU_DESKTOP_COMMANDS
long session_spawn(const slot *r, slot error) {
    if (r[0] != 0x4111 || r[1] || !error || (error & 3) || !valid(error, sizeof(int), 1)) return -22;
    return clone_process(r, error);
}

int session_child_details(void) {
    return child_action.fn > 1 && (child_action.flags & 4);
}

static int linux_child_signal(int number) {
#ifdef __APPLE__
    switch (number) {
    case SIGBUS: return 7;
    case SIGUSR1: return 10;
    case SIGUSR2: return 12;
    case SIGCHLD: return 17;
    case SIGCONT: return 18;
    case SIGSTOP: return 19;
    case SIGTSTP: return 20;
    case SIGURG: return 23;
    case SIGIO: return 29;
    case SIGSYS: return 31;
    }
#endif
    return number;
}

int session_child_waiting(slot mask) {
    return session_child_details() && !(mask & (1ul << 16)) && (watching || reaped.pid);
}

int session_child_change(slot mask, int wait, struct session_child_change *out) {
    if (!session_child_waiting(mask)) return 0;
    if (reaped.pid) {
        *out = reaped;
        reaped = (struct session_child_change){0};
    } else {
        if (!watching) return 0;
        siginfo_t event = {0};
        int rc = waitid(P_ALL, 0, &event, WEXITED | WNOWAIT | (wait ? 0 : WNOHANG));
        if (rc && errno == ECHILD) watching = 0;
        if (rc || event.si_pid <= 0 || event.si_pid == announced) return 0;
        int code = event.si_code == CLD_EXITED ? 1 : event.si_code == CLD_KILLED ? 2 :
                   event.si_code == CLD_DUMPED ? 3 : 0;
        if (!code) return 0;
        announced = event.si_pid;
        int value = code == 1 ? event.si_status : linux_child_signal(event.si_status);
        *out = (struct session_child_change){event.si_pid, code, value, 0};
    }
    out->block = child_action.mask | (1ul << 16);
    return 1;
}
#endif

typedef int64_t linux_usage[18];

static void store_usage(slot dst, const struct rusage *u) {
    int64_t peak = u->ru_maxrss;
#ifdef __APPLE__
    peak /= 1024;
#endif
    linux_usage fields = {
        u->ru_utime.tv_sec, u->ru_utime.tv_usec, u->ru_stime.tv_sec, u->ru_stime.tv_usec,
        peak, u->ru_ixrss, u->ru_idrss, u->ru_isrss, u->ru_minflt, u->ru_majflt, u->ru_nswap,
        u->ru_inblock, u->ru_oublock, u->ru_msgsnd, u->ru_msgrcv, u->ru_nsignals, u->ru_nvcsw, u->ru_nivcsw
    };
    memcpy((void *)dst, fields, sizeof fields);
}

static long resource_usage(int who, slot dst) {
    if (who != 0 && who != -1) return -22;
    if (!valid(dst, sizeof(linux_usage), 1)) return -14;
    struct rusage usage = {0};
    if (getrusage(who ? RUSAGE_CHILDREN : RUSAGE_SELF, &usage)) return error_code();
    store_usage(dst, &usage);
    return 0;
}

static long wait_for_child(const slot *r) {
    if (r[2] & ~11ul) return -22;
    if (r[1] && !valid(r[1], sizeof(int), 1)) return -14;
    if (r[3] && !valid(r[3], sizeof(linux_usage), 1)) return -14;
    int status = 0;
    int options = (r[2] & 1 ? WNOHANG : 0) | (r[2] & 2 ? WUNTRACED : 0);
    if (r[2] & 8) options |= WCONTINUED;
    struct rusage usage = {0};
    pid_t pid = r[3] ? wait4((int)r[0], &status, options, &usage) : waitpid((int)r[0], &status, options);
    if (pid < 0) return error_code();
#ifdef LINXNU_DESKTOP_COMMANDS
    if (pid > 0 && (WIFEXITED(status) || WIFSIGNALED(status))) {
        if (pid == announced) announced = 0;
        else if (session_child_details() && !reaped.pid) {
            int code = WIFEXITED(status) ? 1 : WCOREDUMP(status) ? 3 : 2;
            int value = code == 1 ? WEXITSTATUS(status) : linux_child_signal(WTERMSIG(status));
            reaped = (struct session_child_change){pid, code, value, 0};
        }
    }
#endif
    if (pid > 0 && r[1]) {
        int value = WIFCONTINUED(status) ? 0xffff :
                    WIFEXITED(status) ? WEXITSTATUS(status) << 8 :
                    WIFSIGNALED(status) ? WTERMSIG(status) : (WSTOPSIG(status) << 8) | 127;
        memcpy((void *)r[1], &value, sizeof value);
    }
    if (pid > 0 && r[3]) store_usage(r[3], &usage);
    return pid;
}

#ifdef LINXNU_DESKTOP_COMMANDS
slot session_terminal_handler(int number) {
    if (number == 17) return child_action.fn;
    if (number < 1 || number > SIGWINCH) return 0;
    return terminal_actions[number].fn;
}
#endif

static long child_signal(const slot *r) {
    struct action *target = &child_action;
    if (r[0] != 17) {
#ifdef LINXNU_DESKTOP_COMMANDS
        if (!terminal_native(r[0]) && (!desktop_terminal_active() ||
            (r[0] != 1 && r[0] != 2 && r[0] != 10 && r[0] != 12 && r[0] != 15))) return -38;
        target = &terminal_actions[r[0]];
#else
        return -38;
#endif
    }
    if (r[3] != 8) return -22;
    struct action updated = *target;
    if (r[1]) {
        if (!valid(r[1], sizeof updated, 0)) return -14;
        memcpy(&updated, (const void *)r[1], sizeof updated);
#ifdef LINXNU_DESKTOP_COMMANDS
        if (updated.flags & 4 && (r[0] != 17 || (updated.flags & ~0x14000005ul))) return -38;
#else
        if (updated.flags & 4) return -38;
#endif
        if (updated.fn > 1 && (updated.fn < (slot)app_begin || updated.fn >= (slot)app_end ||
                              updated.fn % 4)) return -22;
    }
    if (r[2] && !valid(r[2], sizeof child_action, 1)) return -14;
#ifdef LINXNU_DESKTOP_COMMANDS
    if (r[1] && r[0] == 17 && (!(updated.flags & 4) || updated.fn <= 1))
        reaped = (struct session_child_change){0};
    if (r[1] && terminal_native(r[0]) && !terminal_disposition((int)r[0], updated.fn))
        return error_code();
#endif
    if (r[2]) memcpy((void *)r[2], target, sizeof child_action);
    *target = updated;
    return 0;
}

static long mask_signals(const slot *r) {
    if (r[3] != 8) return -22;
    slot next_mask = signal_mask;
    if (r[1]) {
        slot mask;
        if (!valid(r[1], sizeof mask, 0)) return -14;
        memcpy(&mask, (const void *)r[1], sizeof mask);
        if (!r[0]) next_mask |= mask;
        else if (r[0] == 1) next_mask &= ~mask;
        else if (r[0] == 2) next_mask = mask;
        else return -22;
    }
    if (r[2]) {
        if (!valid(r[2], sizeof signal_mask, 1)) return -14;
        memcpy((void *)r[2], &signal_mask, sizeof signal_mask);
    }
    signal_mask = next_mask & ~((1ul << 8) | (1ul << 18));
    return 0;
}

static long suspend_for_child(const slot *r) {
    if (r[1] != 8) return -22;
    slot mask;
    if (!valid(r[0], sizeof mask, 0)) return -14;
    memcpy(&mask, (void *)r[0], sizeof mask);
    if (mask & (1ul << 16) || child_action.fn <= 1) return -38;
    siginfo_t event;
    if (waitid(P_ALL, 0, &event, WEXITED | WNOWAIT)) return error_code();
    return (long)child_action.fn;
}

static long new_pipe(slot dst, slot flags) {
#ifdef LINXNU_THREADS
    if (flags & ~(slot)(CLOSE_EXEC | LINUX_NONBLOCK)) return -22;
#else
    if (flags & ~(slot)CLOSE_EXEC) return -22;
#endif
    if (!valid(dst, 2 * sizeof(int), 1)) return -14;
    int indices[2], fds[2];
    indices[0] = free_slot(0);
    if (indices[0] < 0) return -24;
    indices[1] = free_slot(indices[0] + 1);
    if (indices[1] < 0) return -24;
    if (pipe(fds)) return error_code();
    int kind = EXTERNAL;
#ifdef LINXNU_THREADS
    if ((flags & LINUX_NONBLOCK) &&
        (fcntl(fds[0], F_SETFL, O_NONBLOCK) || fcntl(fds[1], F_SETFL, O_NONBLOCK))) {
        long error = error_code();
        close(fds[0]);
        close(fds[1]);
        return error;
    }
    kind = PIPE_END;
#endif
    for (int i = 0; i < 2; ++i)
        files[indices[i]] = (struct handle){fds[i], kind, !!(flags & CLOSE_EXEC), 0};
    memcpy((void *)dst, indices, sizeof indices);
    return 0;
}

static long receive(slot dst, slot n, long rc) {
    if (rc < 0) return rc;
    if (packet.size > n) return -5;
    if (packet.size) memcpy((void *)dst, packet.bytes, packet.size);
    return rc;
}

static long volume_info(slot nr, int token, slot dst, slot length) {
    const slot bytes = 15 * sizeof(slot);
    if (!valid(dst, bytes, 1)) return -14;
    long rc = rpc(nr, token, 0, 0, length);
    if (rc < 0) return rc;
    if (rc || packet.size != bytes) return -5;
    return receive(dst, bytes, rc);
}

static int dirfd_linux(slot handle, const unsigned char *name) {
    if (name[0] == '/' || (int)handle == CWD) return CWD;
    if (!allocated(handle)) return -9;
    return files[handle].local ? -20 : files[handle].fd;
}

static long pair_call(const slot *r) {
    int symlink = r[8] == 36;
    int n = capture_string(r[symlink ? 0 : 1], (char *)packet.bytes, SESSION_PATH);
    if (n < 0) return n;
    int m = capture_string(r[symlink ? 2 : 3], (char *)packet.bytes + n, SESSION_PATH);
    if (m < 0) return m;
    int left = symlink ? CWD : dirfd_linux(r[0], packet.bytes);
    int right = dirfd_linux(r[symlink ? 1 : 2], packet.bytes + n);
    if (left < 0 && left != CWD) return left;
    if (right < 0 && right != CWD) return right;
    return rpc(r[8], left, right, r[8] == 37 || r[8] == 276 ? r[4] : 0, n + m);
}

static long update_times(const slot *r) {
    if (r[2]) {
        if (!valid(r[2], 32, 0)) return -14;
        memcpy(packet.bytes, (const void *)r[2], 32);
    }
    unsigned char *name = packet.bytes + 32;
    int n = r[1] ? capture_string(r[1], (char *)name, SESSION_PATH) : 0;
    if (n < 0) return n;
    if (!n) *name = 0;
    int dir = dirfd_linux(r[0], name);
    if (dir < 0 && dir != CWD) return dir;
    return rpc(88, dir, !!r[2], r[3], n + 32);
}

#ifdef LINXNU_DESKTOP_COMMANDS
static int attach_terminal(int fd) {
    if (terminal_session != getpid() ||
        (ioctl(fd, TIOCSCTTY, 0) && tcgetpgrp(fd) != getpid()) ||
        tcsetpgrp(fd, getpid()) || !terminal_start(fd)) return -1;
    return 0;
}
#endif

static long descriptor_stat(struct handle h, slot address, int extended) {
    slot size = extended ? 256 : 128;
    if (!valid(address, size, 1)) return -14;
    slot mode = h.local == TERMINAL ? 020600 : h.local == TCP_STREAM ? 0140600 : 010600;
    slot inode = (slot)h.fd + 1;
    if (extended) {
        slot fields[32] = {[0] = (4096ul << 32) | 0x71f, [2] = 1, [3] = mode << 32,
                           [4] = inode, [17] = 1ul << 32};
        memcpy((void *)address, fields, sizeof fields);
    } else {
        slot fields[16] = {1, inode, (1ul << 32) | mode, 0, 0, 0, 0, 4096};
        memcpy((void *)address, fields, sizeof fields);
    }
    return 0;
}

static long path_call(const slot *r) {
    slot nr = r[8];
    int plain = nr == 43 || nr == 45 || nr == 49;
    slot dir = plain ? (slot)CWD : r[0], path = plain ? r[0] : r[1];
    if ((nr == 79 || nr == 291) && allocated(dir) && files[dir].local) {
        int extended = nr == 291;
        slot flags = r[extended ? 2 : 3];
        if (path && !valid(path, 1, 0)) return -14;
        if (!path || !*(const unsigned char *)path) {
            if (flags & ~(extended ? 0x7900ul : 0x1900ul)) return -22;
            if (extended && ((flags & 0x6000) == 0x6000 || (r[3] & 0x80000000))) return -22;
            if (!(flags & 0x1000)) return path ? -2 : -14;
            return descriptor_stat(files[dir], r[extended ? 4 : 2], extended);
        }
    }
    int n = capture_string(path, (char *)packet.bytes, SESSION_PATH);
    if (n < 0) return n;
    int token = dirfd_linux(dir, packet.bytes);
    if (token < 0 && token != CWD) return token;
    dir = token;
    if (nr == 43) return volume_info(nr, token, r[1], n);
    if (nr == 45) return rpc(nr, dir, r[1], 0, n);
    if (nr == 54) return rpc(nr, dir, (unsigned)r[2] | (r[3] << 32), r[4], n);
    if (nr == 56) {
        int i = free_slot(0);
        if (i < 0) return i;
#ifdef LINXNU_DESKTOP_COMMANDS
        if (!strcmp((const char *)packet.bytes, "/dev/ptmx")) return desktop_terminal_master(r[2]);
        if (!strncmp((const char *)packet.bytes, "/dev/pts/", 9)) {
            int slave = desktop_terminal_slave((const char *)packet.bytes, r[2]);
            if (slave < 0) return slave;
            int kind = r[2] & 256 ? SLAVE : TERMINAL;
            if (kind == TERMINAL && attach_terminal(slave)) {
                close(slave);
                return -1;
            }
            files[i] = (struct handle){slave, kind, !!(r[2] & CLOSE_EXEC), 0};
            return i;
        }
        enum { SHM_FLAGS = CLOSE_EXEC | 0100000 | 0200 | 0100 | 2 };
        int shm = r[2] == SHM_FLAGS && r[3] == 0600 && n > 10 &&
                  !memcmp(packet.bytes, "/dev/shm/", 9) && !strchr((char *)packet.bytes + 9, '/');
#endif
        long fd = rpc(56, dir, r[2], r[3], n);
        if (fd < 0) return fd;
#ifdef LINXNU_DESKTOP_COMMANDS
        if (shm) {
            int local = desktop_shm_open((int)fd);
            if (local != -95) {
                if (local < 0) session_shm_close((int)fd);
                return local;
            }
        }
#endif
        files[i] = (struct handle){(int)fd, 0, !!(r[2] & CLOSE_EXEC), 0};
        return i;
    }
    if (nr == 79 || nr == 78 || nr == 291) {
        slot dst = nr == 291 ? r[4] : r[2];
        slot size = nr == 79 ? 128 : nr == 291 ? 256 : r[3] < SESSION_PATH ? r[3] : SESSION_PATH;
        if (!valid(dst, size, 1)) return -14;
        slot b = nr == 78 ? size : nr == 79 ? r[3] : r[2];
        return receive(dst, size, rpc(nr, dir, b, nr == 291 ? r[3] : 0, n));
    }
    return rpc(nr, dir, r[2], r[3], n);
}

#ifdef LINXNU_THREADS
#ifdef LINXNU_DESKTOP_COMMANDS
static int interrupt_for_resize(void) {
    if (!(atomic_load_explicit(&terminal_pending, memory_order_relaxed) & RESIZE_BIT) ||
        thread_interrupt_handler(SIGWINCH, terminal_actions[SIGWINCH].fn) != -4) return 0;
    atomic_fetch_and_explicit(&terminal_pending, ~RESIZE_BIT, memory_order_relaxed);
    return 1;
}

static long terminal_read_ready(int fd) {
    if (!raw_terminal_input(fd)) return 0;
    sigset_t block, previous;
    sigemptyset(&block);
    sigaddset(&block, SIGWINCH);
    if (sigprocmask(SIG_BLOCK, &block, &previous)) return error_code();
    long rc = interrupt_for_resize() ? -4 : 0;
    if (!rc) {
        fd_set input;
        FD_ZERO(&input);
        FD_SET(fd, &input);
        if (pselect(fd + 1, &input, NULL, NULL, NULL, &previous) < 0) rc = error_code();
    }
    return sigprocmask(SIG_SETMASK, &previous, NULL) ? error_code() : rc;
}
#endif

static long local_transfer(struct handle h, int reading, unsigned char *data, size_t n) {
    if (status_flags(h.local)) {
        int flags = fcntl(h.fd, F_GETFL);
        if (flags < 0) return error_code();
        if (flags & O_NONBLOCK) {
            ssize_t result = reading ? read(h.fd, data, n) : write(h.fd, data, n);
            return result < 0 ? error_code() : result;
        }
    }
    if (h.local == EXTERNAL || h.local == TERMINAL || h.local == PIPE_END) {
#ifdef LINXNU_DESKTOP_COMMANDS
        if (h.local == TERMINAL && reading && n) {
            long rc = terminal_read_ready(h.fd);
            if (rc) return rc;
        }
#endif
        ssize_t result = thread_stream(h.fd, reading, data, n);
        return result < 0 ? error_code() : result;
    }
    size_t used = 0;
    while (used < n) {
        ssize_t part = reading ? read(h.fd, data, n) :
#ifdef MSG_NOSIGNAL
                       h.local == TCP_STREAM ? send(h.fd, data + used, n - used, MSG_NOSIGNAL) :
#endif
                       write(h.fd, data + used, n - used);
        if (part >= 0) {
            if (reading || !part) return (long)(used + part);
            used += (size_t)part;
            continue;
        }
        if (errno != EAGAIN && errno != EWOULDBLOCK) return used ? (long)used : error_code();
        struct pollfd p = {h.fd, reading ? POLLIN : POLLOUT, 0};
        if (thread_poll(&p, 1, -1) < 0) return used ? (long)used : error_code();
        if (p.revents & POLLNVAL) return used ? (long)used : -9;
    }
    return (long)used;
}

static long local_segments(const slot *r, int vector) {
    struct segment { slot address, length; } parts[1024];
    slot count = vector ? r[2] : 1;
    int reading = r[8] == 63 || r[8] == 65;
    unsigned char data[SESSION_IO];
    if (vector) memcpy(parts, (void *)r[1], count * sizeof *parts);
    else parts[0] = (struct segment){r[1], r[2]};
    slot size = 0;
    for (slot i = 0; i < count && size < SESSION_IO; ++i) {
        struct segment *p = &parts[i];
        if (!p->length) continue;
        if (p->length > SESSION_IO - size) p->length = SESSION_IO - size;
        if (!valid(p->address, p->length, reading)) return -14;
        if (!reading) memcpy(data + size, (void *)p->address, p->length);
        size += p->length;
    }
    long rc = local_transfer(files[r[0]], reading, data, size);
    if (reading && rc > 0) {
        slot copied = 0;
        for (slot i = 0; i < count && copied < (slot)rc; ++i) {
            const struct segment *p = &parts[i];
            if (!p->length) continue;
            slot bytes = p->length < (slot)rc - copied ? p->length : (slot)rc - copied;
            if (!valid(p->address, bytes, 1)) return -14;
            memcpy((void *)p->address, data + copied, bytes);
            copied += bytes;
        }
    }
    return rc;
}
#endif

static long io(const slot *r) {
    slot nr = r[8], dst = r[1], n = r[2] < SESSION_IO ? r[2] : SESSION_IO;
    struct handle h = files[r[0]];
    int reading = nr == 63 || nr == 67 || nr == 61;
    if (n && !valid(dst, n, reading)) return -14;
    if (h.local) {
        if (nr == 61) return -20;
        if (nr == 67 || nr == 68) return -29;
#ifdef LINXNU_THREADS
        return local_segments(r, 0);
#else
        ssize_t rc = reading ? read(h.fd, (void *)dst, n) : write(h.fd, (void *)dst, n);
        return rc < 0 ? error_code() : rc;
#endif
    }
    if (reading) {
        for (;;) {
            long rc = rpc(nr, h.fd, n, r[3], 0);
            if (nr != 63 || rc != -11 || !h.monitor || rpc(25, h.fd, 3, 0, 0))
                return receive(dst, n, rc);
            struct pollfd wait = {h.monitor - 1, POLLIN, 0};
#ifdef LINXNU_THREADS
            if (thread_poll(&wait, 1, -1) < 0) return error_code();
#else
            if (poll(&wait, 1, -1) < 0) return error_code();
#endif
            if (wait.revents != POLLIN || !allocated(r[0]) || files[r[0]].monitor != h.monitor)
                return -9;
            if (n && !valid(dst, n, 1)) return -14;
        }
    }
    if (n) memcpy(packet.bytes, (void *)dst, n);
    return rpc(nr, h.fd, n, r[3], n);
}

static long vectors(const slot *r) {
    if (r[2] > 1024) return -22;
    if (!r[2]) return 0;
    if (!valid(r[1], r[2] * 16, 0)) return -14;
#ifdef LINXNU_THREADS
    if (files[r[0]].local) return local_segments(r, 1);
#endif
    long total = 0;
    for (slot i = 0; i < r[2]; ++i) {
        slot one[9] = {r[0],0,0,0,0,0,0,0,r[8] - 2};
        memcpy(one + 1, (const void *)(r[1] + 16 * i), 16);
        if (!one[2]) continue;
        long n = io(one);
        if (n < 0) return total ? total : n;
        total += n;
        if ((slot)n < one[2]) break;
    }
    return total;
}

struct pollfd session_pollfd(int fd, short events) {
    struct pollfd p = {-1, events & (POLLIN | POLLOUT), 0};
    if (fd < 0) return p;
    if (!allocated(fd)) p.revents = POLLNVAL;
    else if (files[fd].local) {
        p.fd = files[fd].fd;
        if (files[fd].local == TCP_STREAM) p.events |= events & POLLPRI;
    } else if (files[fd].monitor) {
        p.fd = files[fd].monitor - 1;
        p.events &= POLLIN;
    } else p.revents = p.events;
    return p;
}

static long wait_input(const slot *r) {
    struct pollfd local[SESSION_MAX];
    struct entry { int fd; short events, ready; } entries[SESSION_MAX];
    slot count = r[1];
    if (count > SESSION_MAX || r[3]) return -22;
    if (count && !valid(r[0], count * sizeof *entries, 1)) return -14;
    int delay = -1, ready = 0;
    if (r[2]) {
        int64_t ts[2];
        if (!valid(r[2], sizeof ts, 0)) return -14;
        memcpy(ts, (void *)r[2], sizeof ts);
        if (ts[0] < 0 || ts[0] > 2147482 || ts[1] < 0 || ts[1] >= 1000000000) return -22;
        delay = (int)(ts[0] * 1000 + (ts[1] + 999999) / 1000000);
    }
    if (count) memcpy(entries, (void *)r[0], count * sizeof *entries);
    for (slot i = 0; i < count; ++i) {
        local[i] = session_pollfd(entries[i].fd, entries[i].events);
        entries[i].ready = local[i].revents;
        if (entries[i].ready) ++ready;
    }
#ifdef LINXNU_THREADS
    if (thread_poll(local, (nfds_t)count, ready ? 0 : delay) < 0) return error_code();
    if (count && !valid(r[0], count * sizeof *entries, 1)) return -14;
#else
    if (poll(local, (nfds_t)count, ready ? 0 : delay) < 0) return error_code();
#endif
    for (slot i = 0; i < count; ++i) {
        if (local[i].fd < 0 || !local[i].revents) continue;
        entries[i].ready = local[i].revents & (POLLIN | POLLPRI | POLLOUT | POLLERR | POLLHUP | POLLNVAL);
        if (entries[i].ready) ++ready;
    }
    if (count) memcpy((void *)r[0], entries, count * sizeof *entries);
    return ready;
}

long session_call(const slot *r) {
    slot nr = r[8], x = r[0], y = r[1], z = r[2];
#ifdef LINXNU_THREADS
#ifdef LINXNU_DESKTOP_COMMANDS
    if ((nr == 72 || nr == 73) && terminal_client && !thread_concurrent() && interrupt_for_resize()) return -4;
#endif
    if (thread_concurrent()) {
#ifdef LINXNU_SPAWN
        if (nr == 260 && (z & 1)) return wait_for_child(r);
#endif
        if ((nr == 72 && terminal_session) || nr == 77 || nr == 133 || nr == 220 || nr == 260) return -11;
        if (nr == 221) return -16;
    }
#endif
    switch (nr) {
    case 17: case 113: case 160: {
        slot dst = nr == 113 ? y : x;
        slot n = nr == 113 ? 16 : nr == 160 ? 390 : y < SESSION_IO ? y : SESSION_IO;
        if (!valid(dst, n, 1)) return -14;
        return receive(dst, n, rpc(nr, nr == 113 ? x : 0, n, 0, 0));
    }
    case 34: case 35: case 43: case 45: case 48: case 49: case 53: case 54: case 56:
    case 78: case 79: case 291: case 439: case 452:
        return path_call(r);
    case 36: case 37: case 38: case 276: return pair_call(r);
    case 81: return rpc(nr, 0, 0, 0, 0);
    case 26: {
        if (x & ~(slot)(LINUX_NONBLOCK | CLOSE_EXEC)) return -22;
        int i = free_slot(0);
        if (i < 0) return i;
        int monitor;
        long fd = session_watch(channel, x & LINUX_NONBLOCK, &monitor);
        if (fd < 0) return fd;
        files[i] = (struct handle){(int)fd, 0, !!(x & CLOSE_EXEC), monitor + 1};
        return i;
    }
    case 27: case 28: {
        if (!allocated(x)) return -9;
        if (files[x].local) return -22;
        if (nr == 28) return rpc(nr, files[x].fd, y, 0, 0);
        int n = capture_string(y, (char *)packet.bytes, SESSION_PATH);
        return n < 0 ? n : rpc(nr, files[x].fd, (unsigned)z, 0, n);
    }
    case 88: return update_times(r);
    case 59: return new_pipe(x, y);
    case 72:
        if (!allocated(0) || files[0].local != TERMINAL) return -38;
        return terminal_select(files[0].fd, r, valid);
    case 73: return wait_input(r);
    case 77: {
        if (!allocated(x) || !allocated(y)) return -9;
        if (x == y || !files[x].local || !files[y].local || r[3] & ~15ul) return -22;
#ifdef __linux__
        ssize_t n = tee(files[x].fd, files[y].fd, z, (unsigned)r[3]);
        return n < 0 ? error_code() : n;
#else
        return -22;
#endif
    }
    case 96: case 172: case 178: return getpid();
    case 173: return getppid();
#ifdef LINXNU_DESKTOP_COMMANDS
    case 102: case 103: return interval_timer(r);
    case 157: {
        int pid = desktop_terminal_session();
        if (pid > 0) terminal_session = pid;
        return pid;
    }
#endif
    case 154: return terminal_session ? terminal_group(x, y, terminal_session) : -38;
    case 155: return x && x != (slot)getpid() ? -3 : getpgrp();
    case 133: return suspend_for_child(r);
    case 134: return child_signal(r);
    case 135: return mask_signals(r);
    case 165: return resource_usage((int)x, y);
    case 166: return rpc(nr, x, 0, 0, 0);
    case 158: return rpc(nr, x, 0, 0, 0);
    case 144: case 146: {
        int first = nr == 144 ? 176 : 174;
        long id = rpc(first, 0, 0, 0, 0);
        if (id < 0) return id;
        long effective = rpc(first + 1, 0, 0, 0, 0);
        if (effective < 0) return effective;
        return id == effective && (unsigned)x == id ? 0 : -1;
    }
    case 147: case 149: {
        unsigned ids[3];
        long rc = rpc(nr + 1, 0, 0, 0, 0);
        if (rc) return rc;
        if (packet.size != sizeof ids) return -5;
        memcpy(ids, packet.bytes, sizeof ids);
        for (unsigned i = 0; i < 3; i++)
            if ((unsigned)r[i] != UINT_MAX && (unsigned)r[i] != ids[i]) return -1;
        return 0;
    }
    case 148: case 150: {
        for (unsigned i = 0; i < 3; i++)
            if (!valid(r[i], sizeof(unsigned), 1)) return -14;
        long rc = rpc(nr, 0, 0, 0, 0);
        if (rc) return rc;
        if (packet.size != 3 * sizeof(unsigned)) return -5;
        for (unsigned i = 0; i < 3; i++)
            memcpy((void *)r[i], packet.bytes + i * sizeof(unsigned), sizeof(unsigned));
        return 0;
    }
    case 174: case 175: case 176: case 177: return rpc(nr, 0, 0, 0, 0);
    case 220: return clone_process(r, 0);
    case 221: return execute(r);
    case 260: return wait_for_child(r);
    case 279: {
        if (y & ~3ul) return -22;
        int n = capture_string(x, (char *)packet.bytes, 250);
        if (n < 0) return n == -36 ? -22 : n;
        int i = free_slot(0);
        if (i < 0) return i;
        long fd = rpc(nr, y, 0, 0, n);
        if (fd < 0) return fd;
        files[i] = (struct handle){(int)fd, 0, (int)(y & 1), 0};
        return i;
    }
    case 278: {
        if (z & ~3ul) return -22;
        slot n = y < SESSION_IO ? y : SESSION_IO;
        if (!valid(x, n, 1)) return -14;
        arc4random_buf((void *)x, n);
        return n;
    }
    case 23: case 24: case 25: case 29: case 44: case 46: case 50: case 52: case 55: case 57:
    case 61: case 62: case 63: case 64: case 65: case 66: case 67: case 68:
    case 80: case 82: case 83: case 267: break;
    default: return -38;
    }
    if (!allocated(x)) return -9;
    struct handle h = files[x];
    switch (nr) {
    case 23: return duplicate(x, 0, 0, 0);
    case 24:
        if (x == y || z & ~(slot)CLOSE_EXEC) return -22;
        return duplicate(x, y, 1, !!z);
    case 25:
        if (y == 0 || y == 1030) return duplicate(x, z, 0, y == 1030);
        if (y == 1) return h.cloexec;
        if (y == 2) { files[x].cloexec = z & 1; return 0; }
        if (!h.local && (y == 5 || y == 6)) {
            if (!valid(z, SESSION_FLOCK, 0) || (y == 5 && !valid(z, SESSION_FLOCK, 1))) return -14;
            memcpy(packet.bytes, (const void *)z, SESSION_FLOCK);
            long rc = rpc(nr, h.fd, y, 0, SESSION_FLOCK);
            if (rc < 0) return rc;
            if (rc || packet.size != (y == 5 ? SESSION_FLOCK : 0)) return -5;
            if (y == 5) memcpy((void *)z, packet.bytes, SESSION_FLOCK);
            return 0;
        }
        if ((y == 3 && h.local) || (y == 4 && status_flags(h.local))) {
            int flags = fcntl(h.fd, F_GETFL);
            if (flags < 0) return error_code();
            if (y == 3) return (flags & 3) | (status_flags(h.local) && (flags & O_NONBLOCK) ? LINUX_NONBLOCK : 0);
            if (z & ~(slot)(LINUX_NONBLOCK | 131072 | 3)) return -22;
            flags = (flags & ~O_NONBLOCK) | (z & LINUX_NONBLOCK ? O_NONBLOCK : 0);
            return fcntl(h.fd, F_SETFL, flags) ? error_code() : 0;
        }
        if (y != 3 && !(y == 4 && !h.local)) return -22;
        break;
    case 29:
        if (h.monitor && y == 0x541b) {
            if (!valid(z, sizeof(int), 1)) return -14;
            return receive(z, sizeof(int), rpc(nr, h.fd, y, 0, 0));
        }
#ifdef LINXNU_DESKTOP_COMMANDS
        if (y == 0x540e && !z && terminal_session == getpid()) {
            if (h.local == TERMINAL) return 0;
            if (h.local != SLAVE || attach_terminal(h.fd)) return -1;
            files[x].local = TERMINAL;
            return 0;
        }
#endif
        return h.local == TERMINAL ? terminal_control(h.fd, y, z, valid, terminal_session) : -25;
    case 57: return release(x);
    case 61: case 67: case 68: return io(r);
    case 63: case 64: case 65: case 66: {
        long rc = nr < 65 ? io(r) : vectors(r);
#ifdef LINXNU_DESKTOP_COMMANDS
        if (h.local || h.monitor) desktop_session_io((int)x, nr == 63 || nr == 65, rc);
#endif
        return rc;
    }
    case 44: return h.local ? -38 : volume_info(nr, h.fd, y, 0);
    case 80:
        if (h.local) return descriptor_stat(h, y, 0);
        if (!valid(y, 128, 1)) return -14;
        return receive(y, 128, rpc(nr, h.fd, 0, 0, 0));
    default: break;
    }
    if (h.local) return nr == 62 ? -29 : -22;
    return rpc(nr, h.fd, y, z, 0);
}

const struct launch *session_args(void) { return &next; }

int session_begin(int fd, enum session_io io, range_fn check, int services) {
    valid = check;
    channel = fd;
    int terminal = io == SESSION_TERMINAL;
    if (terminal && !terminal_start(0)) return -1;
    terminal_session = terminal ? getpid() : 0;
    for (int i = 0; i < SESSION_MAX; ++i) files[i].fd = -1;
    for (int i = 0; i < 3; ++i) {
        int copy = dup((terminal || io == SESSION_STREAM) && i == 2 ? 1 : i);
        if (copy < 0) return -1;
        files[i] = (struct handle){copy, terminal ? TERMINAL : EXTERNAL, 0, 0};
    }
#ifdef LINXNU_DESKTOP_COMMANDS
    if (terminal || io == SESSION_STREAM) desktop_session_duplicate(1, 2);
#endif
#ifdef LINXNU_ROOT
    struct session_profile profile = {.home = "HOME=/root", .runtime = "XDG_RUNTIME_DIR=/run/user/0"};
    long uid = rpc(175, 0, 0, 0, 0);
    if (uid < 0 || (uid && session_profile(fd, uid, &profile))) return -1;
#endif
    return pack(terminal ? "/bin/bash" : "/bin/sh", 0) ||
           (terminal && (pack("--noprofile", 0) || pack("--norc", 0))) ||
           pack(terminal || io == SESSION_CONSOLE ? "-i" : "-s", 0) ||
           (terminal && (pack("TERM=xterm-256color", 1) || pack("LC_CTYPE=C.UTF-8", 1) || pack("HISTFILE=", 1))) ||
           ((services & SESSION_BUS) && pack("DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/linxnu-bus", 1)) ||
           ((services & SESSION_NIRI) && pack("NIRI_SOCKET=/tmp/linxnu-niri", 1)) ||
           ((services & SESSION_WAYLAND) && pack("XDG_SESSION_TYPE=wayland", 1)) ||
#ifdef LINXNU_ROOT
           ((services & SESSION_WAYLAND) && pack("WAYLAND_DISPLAY=linxnu-wayland", 1)) ||
           ((services & SESSION_WAYLAND) && pack(SESSION_CURSOR_PATH, 1)) ||
           pack(profile.runtime, 1) || pack("TMPDIR=/tmp", 1) ||
           (uid && (pack(profile.user, 1) || pack(profile.login, 1))) ||
           pack(profile.home, 1) || pack("PATH=/usr/sbin:/usr/bin:/sbin:/bin", 1) ||
#else
           ((services & SESSION_WAYLAND) && pack("WAYLAND_DISPLAY=/tmp/linxnu-wayland", 1)) ||
           pack("HOME=/home", 1) || pack("PATH=/bin", 1) ||
#endif
           pack("PS1=linxnu> ", 1) || pack("LANG=C", 1);
}
