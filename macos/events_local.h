enum { NODE_COUNT = 32, BACKLOG = 16, UNIX_PATH = 108 };

struct queued_client {
    int handle;
    word client;
    int pid;
};

struct node {
    char path[UNIX_PATH];
    word inode;
    int linked, refs, lock_file, writer, limit, count;
    struct queued_client queued[BACKLOG];
    enum desktop_endpoint endpoint;
};

struct unix_name {
    uint16_t family;
    char path[UNIX_PATH];
};

static struct node nodes[NODE_COUNT];
static pthread_mutex_t local_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t local_change = PTHREAD_COND_INITIALIZER;
static int online;
static word incarnation;

#ifdef LINXNU_DESKTOP_COMMANDS
static int requests = -1, session_pid, services;

void desktop_command_requests(int fd, int pid, int enabled) {
    requests = fd;
    session_pid = pid;
    services = enabled;
}

int desktop_audio_open(void) {
    if (requests < 3 || !(services & SESSION_WAYLAND)) return -19;
    int pair[2];
    if (pair_create(pair)) return -19;
    int32_t request[] = {getpid(), SESSION_AUDIO};
    int sent = desktop_rights(requests, request, sizeof request, pair[1], -1);
    close(pair[1]);
    int flags = fcntl(pair[0], F_GETFL);
    struct timeval timeout = {.tv_sec = 5};
    if (sent && flags >= 0 && lx_pool_reply(pair[0], 'R', NULL) &&
        !fcntl(pair[0], F_SETFL, flags & ~O_NONBLOCK) &&
        !setsockopt(pair[0], SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof timeout) &&
        !setsockopt(pair[0], SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout)) return pair[0];
    close(pair[0]);
    return -19;
}

int desktop_open_document(const char *path, enum document_editor editor) {
    if (requests < 3 || !(services & SESSION_WAYLAND) || !path || *path != '/' ||
        (editor != DOCUMENT_L3AFPAD && editor != DOCUMENT_GNOME)) return 0;
    struct {
        int32_t pid, service;
        char editor, name[1232];
    } request = {getpid(), SESSION_DOCUMENT, (char)editor, {0}};
    size_t length = strnlen(path, sizeof request.name + 1);
    if (length > sizeof request.name) return 0;
    memcpy(request.name, path, length);
    int pair[2];
    if (pair_create(pair)) return 0;
    int sent = desktop_rights(requests, &request, 9 + length, pair[1], -1);
    close(pair[1]);
    int opened = sent && lx_pool_reply(pair[0], 'O', NULL);
    close(pair[0]);
    return opened;
}

static int join_terminal(void) {
    if (requests < 3 || !(services & SESSION_WAYLAND)) return -1;
    int pair[2];
    if (pair_create(pair)) return -1;
    int32_t request[] = {getpid(), SESSION_PTY_CHILD};
    int joined = desktop_rights(requests, request, sizeof request, pair[1], -1) &&
                 lx_pool_reply(pair[0], 'T', NULL);
    close(pair[1]);
    if (joined) return pair[0];
    close(pair[0]);
    return -1;
}

static int receive_command_peer(int fd, int expected) {
    int peer;
    if (!lx_pool_reply(fd, (unsigned char)expected, &peer)) {
        if (expected != 'X') fprintf(stderr, "Desktop command channel %c failed (errno %d)\n", expected, errno);
        return -1;
    }
    if (peer >= 3 && lx_unnamed_socket(peer, SOCK_STREAM) && !configure(peer)) {
#ifdef SO_NOSIGPIPE
        int on = 1;
        if (setsockopt(peer, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on)) {
            close(peer);
            return -1;
        }
#endif
        return peer;
    }
    close(peer);
    return -1;
}

static long command_peer(struct object *o, const char *path, int service) {
    if (requests < 3 || session_pid <= 0 || !(services & service)) return -2;
    if (service == SESSION_WAYLAND && connected) {
        if (mapped_bytes || backing_bytes || pool_socket < 0) return -111;
        for (int i = 0; i < COUNT; ++i)
            if (objects[i].kind == DISPLAY || objects[i].kind == SHARED) return -111;
        close(pool_socket);
        pool_socket = -1;
        connected = 0;
    }
    int pair[2], rc = pair_create(pair);
    if (rc) return rc;
    int32_t request[] = {getpid(), service, peer_uid, peer_gid};
    size_t length = service == SESSION_BUS && peer_uid ? sizeof request : 2 * sizeof *request;
    if (!desktop_rights(requests, request, length, pair[1], -1)) {
        close_pair(pair);
        return -111;
    }
    if (service == SESSION_NIRI || service == SESSION_WAYLAND) {
        int wayland = service == SESSION_WAYLAND;
        int peer = receive_command_peer(pair[0], wayland ? 'W' : 'I');
        int allocator = wayland && peer >= 0 ? receive_command_peer(pair[0], 'A') : -1;
        int received = peer >= 0 && (!wayland || allocator >= 0) && lx_pool_tag(pair[0], 'R', -1);
        close_pair(pair);
        if (!received) {
            if (peer >= 0) close(peer);
            if (allocator >= 0) close(allocator);
            return -111;
        }
        if (wayland) {
            int flags = fcntl(allocator, F_GETFL);
            if (flags < 0 || fcntl(allocator, F_SETFL, flags & ~O_NONBLOCK)) {
                close(allocator);
                close(peer);
                return -111;
            }
            pool_socket = allocator;
            connected = 1;
        }
        o->handle = peer;
    } else {
        close(pair[1]);
        o->handle = pair[0];
        o->peer_pid = session_pid;
    }
    o->kind = service == SESSION_WAYLAND ? DISPLAY : PEER;
    memcpy(o->peer, path, strlen(path) + 1);
    refresh(o, IN | OUT | HUP);
    return 0;
}
#endif

#if defined(LINXNU_QT) || defined(LINXNU_BUS)
static int streams[STREAM_COUNT] = {-1, -1, -1, -1, -1, -1, -1};
static int daemon_pid;

int desktop_import(enum desktop_stream stream, int fd) {
    if ((unsigned)stream >= STREAM_COUNT || fd < 3) return 0;
    pthread_mutex_lock(&local_lock);
    int ok = online && streams[stream] < 0;
    for (int i = 0; i < STREAM_COUNT; ++i) if (streams[i] == fd) ok = 0;
    if (ok && configure(fd)) ok = 0;
    if (ok) streams[stream] = fd;
    pthread_mutex_unlock(&local_lock);
    return ok;
}

int desktop_bus_import(int fd, int pid) {
    if (pid < 1 || !desktop_import(STREAM_BUS, fd)) return 0;
    daemon_pid = pid;
    return 1;
}

static long imported_peer(struct object *o, enum desktop_stream stream, const char *path) {
    pthread_mutex_lock(&local_lock);
    int fd = streams[stream];
    streams[stream] = -1;
    pthread_mutex_unlock(&local_lock);
    if (fd < 0) return -2;
    o->handle = fd;
    o->kind = PEER;
    if (stream == STREAM_BUS) o->peer_pid = daemon_pid;
    memcpy(o->peer, path, strlen(path) + 1);
    refresh(o, IN | OUT | HUP);
    return 0;
}
#endif

static int local_socket(const struct object *o) {
    return o->kind == UNBOUND || o->kind == LISTENER || o->kind == PEER || o->kind == DISPLAY;
}

static void drain(struct node *n) {
    while (n->count) {
        struct queued_client q = n->queued[--n->count];
        if (q.client) peer_closed(q.client);
        close(q.handle);
    }
    if (n->limit) close(n->writer);
    n->limit = 0;
    n->writer = -1;
}

static void listeners_start(void) {
    pthread_mutex_lock(&local_lock);
    ++incarnation;
    online = 1;
    pthread_mutex_unlock(&local_lock);
}

static void listeners_stop(void) {
    pthread_mutex_lock(&local_lock);
    online = 0;
#if defined(LINXNU_QT) || defined(LINXNU_BUS)
    for (int i = 0; i < STREAM_COUNT; ++i) {
        if (streams[i] >= 0) close(streams[i]);
        streams[i] = -1;
    }
#endif
    for (int i = 0; i < NODE_COUNT; ++i) drain(&nodes[i]);
    memset(nodes, 0, sizeof nodes);
    pthread_cond_broadcast(&local_change);
    pthread_mutex_unlock(&local_lock);
}

static void detach(struct object *o) {
    pthread_mutex_lock(&local_lock);
    struct node *n = o->node;
    if (n->refs && !--n->refs) {
        drain(n);
        if (!n->linked) *n = (struct node){0};
    }
    o->node = NULL;
    pthread_cond_broadcast(&local_change);
    pthread_mutex_unlock(&local_lock);
}

static int decimal(const char **cursor, unsigned limit, unsigned *result) {
    const char *p = *cursor;
    unsigned value = 0, digits = 0;
    while (*p >= '0' && *p <= '9') {
        unsigned digit = (unsigned)(*p++ - '0');
        if (++digits > 10 || value > (limit - digit) / 10) return 0;
        value = value * 10 + digit;
    }
    if (!digits) return 0;
    *result = value;
    *cursor = p;
    return 1;
}

static enum desktop_endpoint classify(const char *path, int *lock_file) {
    *lock_file = 0;
#ifdef LINXNU_DESKTOP_COMMANDS
    if (!strncmp(path, "/run/user/", 10)) {
        char endpoint[64];
        snprintf(endpoint, sizeof endpoint, "/run/user/%d/pcmanfm-socket--0", peer_uid);
        if (!strcmp(path, endpoint)) return DESKTOP_PRIVATE;
    }
#endif
    const char *cursor = desktop_runtime_relative(path);
    if (!cursor || !*cursor) return 0;
    ++cursor;
#ifdef LINXNU_BUS
    if (!strcmp(cursor, "linxnu-bus")) return DESKTOP_BUS;
#endif
#ifdef LINXNU_QT
    const char directory[] = "quickshell/by-id/";
    if (!strncmp(cursor, directory, sizeof directory - 1)) {
        cursor += sizeof directory - 1;
        size_t n = strspn(cursor, "abcdefghijklmnopqrstuvwxyz0123456789");
        return n && n <= 32 && !strcmp(cursor + n, "/ipc.sock") ? DESKTOP_QS_IPC : 0;
    }
#endif
    int ipc = !strncmp(cursor, "niri.", 5);
    if (ipc) cursor += 5;
    if (strncmp(cursor, "wayland-", 8)) return 0;
    cursor += 8;
    unsigned number;
    if (!decimal(&cursor, 65535, &number)) return 0;
    if (ipc) {
        unsigned pid;
        if (*cursor++ != '.' || !decimal(&cursor, INT_MAX, &pid) ||
            pid != (unsigned)getpid() || strcmp(cursor, ".sock")) return 0;
        return DESKTOP_NIRI_IPC;
    }
    if (*cursor) {
        if (strcmp(cursor, ".lock")) return 0;
        *lock_file = 1;
    }
    return DESKTOP_WAYLAND;
}

static struct node *find_node(const char *path) {
    for (int i = 0; i < NODE_COUNT; ++i)
        if (nodes[i].linked && !strcmp(path, nodes[i].path)) return &nodes[i];
    return NULL;
}

static struct node *add_node(const char *path, enum desktop_endpoint endpoint, int lock_file) {
    for (int i = 0; i < NODE_COUNT; ++i) {
        struct node *n = &nodes[i];
        if (n->linked || n->refs) continue;
        *n = (struct node){.inode = ++generation, .linked = 1, .writer = -1,
                           .lock_file = lock_file, .endpoint = endpoint};
        memcpy(n->path, path, strlen(path) + 1);
        return n;
    }
    return NULL;
}

static long open_lock(const char *path, struct node *n, word flags) {
    if ((flags & 3) != 2 || (flags & ~(word)(CE | NB | 131072 | 64 | 128 | 512 | 2))) return -22;
    if (n && (flags & 128) && (flags & 64)) return -17;
    if (!n && !(flags & 64)) return -2;
    int fd = create(LOCKFILE, (int)flags, -1);
    if (fd < 0) return fd;
    if (!n) n = add_node(path, DESKTOP_WAYLAND, 1);
    if (!n) {
        release(fd);
        return -28;
    }
    struct object *o = lookup(fd);
    o->node = n;
    o->identity = n->inode;
    ++n->refs;
    return fd;
}

static int local_path(const word *r, thread_range valid, long *result) {
    char path[UNIX_PATH];
    word i = 0;
    for (; i < sizeof path; ++i) {
        if (r[1] > ULONG_MAX - i || !valid(r[1] + i, 1, 0)) return 0;
        path[i] = *(const char *)(r[1] + i);
        if (!path[i]) break;
        if (i < 5 && path[i] != "/tmp/"[i] && path[i] != "/run/"[i]) return 0;
    }
    if (i == sizeof path) return 0;
    enum { A64_TMPFILE = 0x404000 };
    if (connected && r[8] == 56 && r[2] == (A64_TMPFILE | CE | 2) &&
        (!strcmp(path, "/tmp") || !strcmp(path, runtime_dir))) {
        *result = private_backing(CE, 1, 1);
        return 1;
    }
    int lock_file;
    if (!classify(path, &lock_file)) return 0;
    pthread_mutex_lock(&local_lock);
    struct node *n = find_node(path);
    long rc = -2;
    if (r[8] == 56) {
        if (lock_file) rc = open_lock(path, n, r[2]);
        else if (n || (r[2] & 64)) rc = -6;
    } else if (n) {
        if (r[8] == 35) {
            if (r[2]) rc = -22;
            else {
                n->linked = 0;
                if (!n->refs) *n = (struct node){0};
                pthread_cond_broadcast(&local_change);
                rc = 0;
            }
        } else if (r[8] == 48 || r[8] == 439) rc = r[2] & 1 ? -13 : 0;
        else {
            int extended = r[8] == 291;
            uint32_t mode = lock_file ? 0100600 : 0140600;
            rc = file_stat(valid, extended, r[extended ? 4 : 2], mode, 1, n->inode, 0);
        }
    }
    pthread_mutex_unlock(&local_lock);
    *result = rc;
    return 1;
}

static long local_stat(const word *r, thread_range valid, struct object *o) {
    int extended = r[8] == 291;
    word address = r[1];
    if (r[8] != 80) {
        if (!valid(r[1], 1, 0)) return -14;
        if (*(const unsigned char *)r[1]) return -20;
        if (!(r[extended ? 2 : 3] & 0x1000)) return -2;
        address = r[extended ? 4 : 2];
    }
    uint32_t mode = o->kind == LOCKFILE ? 0100600 : 0140600;
    return file_stat(valid, extended, address, mode, o->node ? o->node->linked : 0,
                     o->identity, 0);
}

static long file_lock(const word *r, int fd, struct object *o) {
    if (o->kind != LOCKFILE) return -95;
    int op = (int)r[1] & ~4;
    if (op != 1 && op != 2 && op != 8) return -22;
    if (op == 8) {
        o->locked = 0;
        notify();
        return 0;
    }
    word token = slots[fd - FIRST].generation;
    for (;;) {
        if (slots[fd - FIRST].generation != token) return -9;
        int busy = 0;
        for (int i = 0; i < COUNT; ++i) {
            struct object *other = &objects[i];
            if (other != o && other->node == o->node && other->locked &&
                (op == 2 || other->locked == 2)) busy = 1;
        }
        if (!busy) {
            o->locked = op;
            notify();
            return 0;
        }
        if (r[1] & 4) return -11;
        signal_pending();
        struct survey s = {.until = UINT64_MAX};
        int rc = wait_survey(&s);
        if (rc) return rc;
    }
}

static int queue_peer(struct node *n, int handle, word client, int pid) {
    if (!n || !n->limit || n->count >= n->limit) return 0;
    unsigned char byte = 1;
    ssize_t written;
    do written = write(n->writer, &byte, 1); while (written < 0 && errno == EINTR);
    if (written != 1) return 0;
    n->queued[n->count++] = (struct queued_client){handle, client, pid};
    return 1;
}

#ifdef LINXNU_BUS
int desktop_bus_accept(int fd, int pid) {
    if (fd < 3 || pid < 1 || configure(fd)) return 0;
#ifdef SO_NOSIGPIPE
    int on = 1;
    if (setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on)) return 0;
#endif
    pthread_mutex_lock(&local_lock);
    int ok = online && queue_peer(find_node("/tmp/linxnu-bus"), fd, 0, pid);
    pthread_mutex_unlock(&local_lock);
    return ok;
}
#endif

static int queue_client(struct node *n, int host) {
    if (!n->limit) return -111;
    if (n->count >= n->limit) return -11;
    int pair[2], rc = pair_create(pair);
    if (rc) return rc;
    if (host) {
        int flags = fcntl(pair[0], F_GETFL);
        if (flags < 0 || fcntl(pair[0], F_SETFL, flags & ~O_NONBLOCK)) {
            close_pair(pair);
            return -5;
        }
    }
    word client = 0;
    if (host && n->endpoint == DESKTOP_WAYLAND && !(client = new_peer(pair[0]))) {
        close_pair(pair);
        return -24;
    }
    if (!queue_peer(n, pair[1], client, 0)) {
        if (client) forget_peer(pair[0]);
        close_pair(pair);
        return -5;
    }
    return pair[0];
}

static void cancel_connect(void *context) {
    int fd = *(int *)context;
    if (fd >= 0) {
        forget_peer(fd);
        close(fd);
    }
    pthread_mutex_unlock(&local_lock);
}

int desktop_listener_connect(enum desktop_endpoint endpoint, int timeout_ms) {
    if ((endpoint != DESKTOP_WAYLAND && endpoint != DESKTOP_NIRI_IPC && endpoint != DESKTOP_QS_IPC) ||
        timeout_ms < 0 || timeout_ms > 300000) return -22;
    uint64_t until = now(0) + (uint64_t)timeout_ms * MS;
    struct timespec limit = {(time_t)(until / NS), (long)(until % NS)};
    pthread_mutex_lock(&local_lock);
    word epoch = incarnation;
    int result = -125;
    pthread_cleanup_push(cancel_connect, &result);
    while (online && epoch == incarnation) {
        struct node *match = NULL;
        for (int i = 0; i < NODE_COUNT; ++i) {
            struct node *n = &nodes[i];
            if (n->linked && n->endpoint == endpoint && n->limit && !n->lock_file) {
                match = n;
                break;
            }
        }
        if (match && match->count < match->limit) {
            int previous;
            pthread_setcancelstate(PTHREAD_CANCEL_DISABLE, &previous);
            result = queue_client(match, 1);
            pthread_setcancelstate(previous, NULL);
            pthread_testcancel();
            break;
        }
        if (!timeout_ms) {
            result = match ? -11 : -2;
            break;
        }
        int error = pthread_cond_timedwait(&local_change, &local_lock, &limit);
        if (error) {
            result = error == ETIMEDOUT ? -110 : -5;
            break;
        }
    }
    pthread_cleanup_pop(0);
    pthread_mutex_unlock(&local_lock);
    return result;
}

static int make_local(enum kind kind, int flags, int handle) {
    int fd = create(kind, flags, handle);
    if (fd >= 0) lookup(fd)->identity = generation;
    return fd;
}

#ifdef LINXNU_DESKTOP_COMMANDS
static int network_enabled(void) {
    int access = SESSION_BUS | SESSION_NIRI | SESSION_WAYLAND | SESSION_TCP;
    return channel[0] >= 0 && requests >= 3 && session_pid > 0 && services == access;
}

static long name_socket(const word *r) {
    if (r[2] && r[2] != 17) return -93;
    int pair[2];
    if (socketpair(AF_UNIX, SOCK_DGRAM, 0, pair)) return failure(errno);
    int fd = pair[0] < 3 || pair[1] < 3 ? -9 :
             configure(pair[0]) || configure(pair[1]) ? (int)failure(errno) : make_local(PEER, (int)r[1], pair[0]);
    if (fd < 0) close_pair(pair);
    else {
        struct object *o = lookup(fd);
        o->domain = (int)r[0];
        o->resolver = pair[1];
    }
    return fd;
}

static long name_query(struct object *o, struct request *req) {
    if (!network_enabled() || !o->peer[0]) return -107;
    if (req->total < 12 || req->total > 1232) return -90;
    struct {
        int32_t pid, service;
        unsigned char query[1232];
    } record = {.pid = getpid(), .service = SESSION_TCP};
    transfer(req, 0, 0, record.query, req->total);
    return desktop_rights(requests, &record, 8 + req->total, o->resolver, -1) ? (long)req->total : -5;
}

static long name_batch(const word *r, thread_range valid, int fd, struct object *o) {
    if (r[2] > 2) return -95;
    for (word i = 0; i < r[2]; ++i) {
        word header = r[1] + i * 64, result = header + sizeof(struct linux_message);
        if (header < r[1] || result < header || !valid(result, 4, 1)) return i ? (long)i : -14;
        word call[9] = {(word)fd, header, r[3], [8] = 211};
        long rc = message_call(call, valid, fd, o);
        if (rc < 0) return i ? (long)i : rc;
        uint32_t n = (uint32_t)rc;
        memcpy((void *)result, &n, 4);
    }
    return (long)r[2];
}

static long network_open(const word *r) {
    if (!network_enabled()) return -97;
    if ((r[1] & ~(word)(CE | NB)) == 2) return name_socket(r);
    if ((r[1] & ~(word)(CE | NB)) != 1 || (r[2] && r[2] != 6)) return -93;
    int domain = r[0] == 2 ? AF_INET : AF_INET6;
    int host = socket(domain, SOCK_STREAM, IPPROTO_TCP);
    if (host < 0) return failure(errno);
    int bad = configure(host);
#ifdef SO_NOSIGPIPE
    int enabled = 1;
    if (!bad) bad = setsockopt(host, SOL_SOCKET, SO_NOSIGPIPE, &enabled, sizeof enabled);
#endif
    int fd = bad ? (int)failure(errno) : make_local(PEER, (int)r[1], host);
    if (fd < 0) close(host);
    else lookup(fd)->domain = (int)r[0];
    return fd;
}

union tcp_address {
    struct sockaddr address;
    struct sockaddr_in v4;
    struct sockaddr_in6 v6;
};

_Static_assert(sizeof(struct sockaddr_in) == 16 && offsetof(struct sockaddr_in, sin_port) == 2 &&
               offsetof(struct sockaddr_in, sin_addr) == 4 && sizeof(struct sockaddr_in6) == 28 &&
               offsetof(struct sockaddr_in6, sin6_port) == 2 && offsetof(struct sockaddr_in6, sin6_addr) == 8 &&
               offsetof(struct sockaddr_in6, sin6_scope_id) == 24, "IPv4 and IPv6 socket layouts");

static int tcp_error(int host) {
    int value;
    socklen_t length = sizeof value;
    if (getsockopt(host, SOL_SOCKET, SO_ERROR, &value, &length)) return (int)failure(errno);
    return value ? (int)failure(value) : 0;
}

static long tcp_connect(const word *r, thread_range valid, int fd, struct object *o) {
    union tcp_address target = {0};
    socklen_t length = o->domain == 2 ? 16 : 28;
    if (r[2] < length || r[2] > 128) return -22;
    if (!valid(r[1], length, 0)) return -14;
    memcpy(&target, (void *)r[1], length);
    uint16_t domain;
    memcpy(&domain, &target, 2);
    if (domain != o->domain) return -97;
#ifdef __APPLE__
    target.address.sa_len = (uint8_t)length;
#endif
    target.address.sa_family = domain == 2 ? AF_INET : AF_INET6;
    if (!connect(o->handle, &target.address, length)) {
        refresh(o, OUT);
        return 0;
    }
    if (errno != EINPROGRESS) return failure(errno);
    refresh(o, OUT);
    if (o->flags & NB) return -115;
    word token = slots[fd - FIRST].generation;
    for (;;) {
        signal_pending();
        struct survey s = {.until = UINT64_MAX, .count = 1};
        s.fds[0] = (struct pollfd){o->handle, POLLOUT, 0};
        int rc = wait_survey(&s);
        if (rc) return rc;
        if (slots[fd - FIRST].generation != token) return -9;
        if (s.fds[0].revents) return tcp_error(o->handle);
    }
}

static long tcp_result(thread_range valid, word data, word size, const void *source, uint32_t length, int truncate) {
    if (!valid(size, 4, 0) || !valid(size, 4, 1)) return -14;
    uint32_t n;
    memcpy(&n, (void *)size, 4);
    if (n > INT_MAX) return -22;
    if (n > length) n = length;
    if (n && !valid(data, n, 1)) return -14;
    if (n) memcpy((void *)data, source, n);
    if (truncate) length = n;
    memcpy((void *)size, &length, 4);
    return 0;
}

static long name_call(const word *r, thread_range valid, int fd, struct object *o) {
    uint32_t size = o->domain == 2 ? 16 : 28;
    if (r[8] == 208 || r[8] == 209) {
        if (!(o->domain == 2 ? !r[1] && r[2] == 11 : r[1] == 41 && r[2] == 25)) return -92;
        if (r[8] == 209) return tcp_result(valid, r[3], r[4], &o->report_errors, sizeof(int), 1);
        if (r[4] != sizeof(int)) return -22;
        if (!valid(r[3], sizeof(int), 0)) return -14;
        int report;
        memcpy(&report, (void *)r[3], sizeof report);
        o->report_errors = !!report;
        return 0;
    }
    if (r[8] == 203) {
        if (r[2] < size || r[2] > 128) return -22;
        if (!valid(r[1], size, 0)) return -14;
        uint16_t fields[2];
        memcpy(fields, (void *)r[1], sizeof fields);
        if (fields[0] != o->domain) return -97;
        if (fields[1] != htons(53)) return -95;
        if (o->peer[0] && memcmp(o->peer, (void *)r[1], size)) return -106;
        memcpy(o->peer, (void *)r[1], size);
        return 0;
    }
    if (!o->peer[0]) return -107;
    if (r[8] == 205) return tcp_result(valid, r[1], r[2], o->peer, size, 0);
    if (r[8] == 206) return io_wait(r, valid, fd, o);
    if (r[8] != 207) return -95;
    word read[9];
    memcpy(read, r, sizeof read);
    read[4] = 0;
    long n = io_wait(read, valid, fd, o);
    if (n < 0 || !r[4]) return n;
    long rc = tcp_result(valid, r[4], r[5], o->peer, size, 0);
    return rc ? rc : n;
}

static long tcp_name(const word *r, thread_range valid, struct object *o) {
    union tcp_address endpoint = {0};
    socklen_t length = sizeof endpoint;
    int rc = r[8] == 204 ? getsockname(o->handle, &endpoint.address, &length) :
                           getpeername(o->handle, &endpoint.address, &length);
    if (rc) return failure(errno);
    uint16_t domain = (uint16_t)o->domain;
    if (length != (domain == 2 ? 16u : 28u) || endpoint.address.sa_family != (domain == 2 ? AF_INET : AF_INET6))
        return -5;
    if (domain == 2) memset(endpoint.v4.sin_zero, 0, sizeof endpoint.v4.sin_zero);
    memcpy(&endpoint, &domain, 2);
    return tcp_result(valid, r[1], r[2], &endpoint, length, 0);
}

static long tcp_option(const word *r, thread_range valid, struct object *o) {
    int level, option, value;
    int set = r[8] == 208;
    if (r[1] == 1) {
        level = SOL_SOCKET;
        switch (r[2]) {
        case 2: option = SO_REUSEADDR; break;
        case 3: case 4: case 38: case 39:
            if (set) return -92;
            value = r[2] == 3 ? 1 : r[2] == 4 ? -tcp_error(o->handle) : r[2] == 38 ? 6 : o->domain;
            return tcp_result(valid, r[3], r[4], &value, 4, 1);
        case 7: option = SO_SNDBUF; break;
        case 8: option = SO_RCVBUF; break;
        case 9: option = SO_KEEPALIVE; break;
        default: return -92;
        }
    } else if (r[1] == 6) {
        level = IPPROTO_TCP;
        switch (r[2]) {
        case 1: option = TCP_NODELAY; break;
#ifdef __APPLE__
        case 4: option = TCP_KEEPALIVE; break;
#else
        case 4: option = TCP_KEEPIDLE; break;
#endif
        case 5: option = TCP_KEEPINTVL; break;
        case 6: option = TCP_KEEPCNT; break;
        default: return -92;
        }
    } else if (r[1] == 41 && r[2] == 26 && o->domain == 10) {
        level = IPPROTO_IPV6;
        option = IPV6_V6ONLY;
    } else return -92;
    socklen_t length = sizeof value;
    if (set) {
        if (r[4] < length || r[4] > INT_MAX) return -22;
        if (!valid(r[3], length, 0)) return -14;
        memcpy(&value, (void *)r[3], length);
        return setsockopt(o->handle, level, option, &value, length) ? failure(errno) : 0;
    }
    if (getsockopt(o->handle, level, option, &value, &length)) return failure(errno);
    if ((r[1] == 1 && (r[2] == 2 || r[2] == 9)) || (r[1] == 6 && r[2] == 1) || r[1] == 41) value = !!value;
    return tcp_result(valid, r[3], r[4], &value, length, 1);
}

static long tcp_call(const word *r, thread_range valid, int fd, struct object *o) {
    switch (r[8]) {
    case 203: return tcp_connect(r, valid, fd, o);
    case 204: case 205: return tcp_name(r, valid, o);
    case 208: case 209: return tcp_option(r, valid, o);
    default: return -95;
    }
}

static long redirected_tcp(const word *r, thread_range valid, int fd, int host) {
    if (!network_enabled()) return -9;
    if (r[8] == 203) return -106;
    if (r[8] == 206 || r[8] == 207) {
        int reading = r[8] == 207;
        if (r[4] || (r[3] & ~(reading ? 0x40ul : 0x4040ul))) return -95;
        if (r[2] > INT_MAX) return -22;
        if (r[3] & 0x40) {
            struct request req = {.count = 1, .total = r[2], .vec = {{(void *)r[1], r[2]}}};
            if (!accessible(&req, valid, reading)) return -14;
            struct object peer = {.kind = PEER, .handle = host};
            long n = stream_io(&peer, &req, reading);
            desktop_session_io(fd, reading, n);
            return n;
        }
        word call[9] = {r[0], r[1], r[2], [8] = reading ? 63 : 64};
        return session_call(call);
    }
    if (r[8] == 210) {
        if (r[1] > 2) return -22;
        int how = r[1] == 0 ? SHUT_RD : r[1] == 1 ? SHUT_WR : SHUT_RDWR;
        if (shutdown(host, how)) return failure(errno);
        notify();
        return 0;
    }
    union tcp_address address;
    socklen_t size = sizeof address;
    if (getsockname(host, &address.address, &size)) return failure(errno);
    struct object peer = {.kind = PEER, .handle = host, .domain = address.address.sa_family == AF_INET ? 2 : 10};
    return tcp_call(r, valid, fd, &peer);
}
#endif

static long local_create(const word *r, thread_range valid) {
#ifdef LINXNU_DESKTOP_COMMANDS
    if (r[8] == 198 && (r[0] == 2 || r[0] == 10)) return network_open(r);
#endif
    if ((int)r[0] != 1) return -97;
    if (((int)r[1] & ~(CE | NB)) != 1 || (int)r[2]) return -93;
    if (r[8] == 198) return make_local(UNBOUND, (int)r[1], -1);
    if (!valid(r[3], 8, 1)) return -14;
    int pair[2], fds[2], rc = pair_create(pair);
    if (rc) return rc;
    fds[0] = make_local(PEER, (int)r[1], pair[0]);
    if (fds[0] < 0) {
        close_pair(pair);
        return fds[0];
    }
    fds[1] = make_local(PEER, (int)r[1], pair[1]);
    if (fds[1] < 0) {
        release(fds[0]);
        close(pair[1]);
        return fds[1];
    }
    memcpy((void *)r[3], fds, sizeof fds);
    return 0;
}

#ifdef LINXNU_DESKTOP_COMMANDS
static int display_key(const char *path, size_t size) {
    static const char prefix[] = "/tmp/.X11-unix/X";
    int abstract = !*path;
    if (size < sizeof prefix + abstract || strncmp(path + abstract, prefix, sizeof prefix - 1)) return -1;
    const char *number = path + abstract + sizeof prefix - 1;
    const char *cursor = number;
    unsigned key;
    if (!decimal(&cursor, 15, &key) || *cursor || (*number == '0' && cursor != number + 1) ||
        (abstract && size != (size_t)(cursor-path))) return -1;
    return (int)key + 16 * abstract;
}

static int display_identity(int fd) {
    int32_t id = 0;
    int64_t until = lx_pool_ms() + 10000;
    for (size_t offset = 0; offset < sizeof id;) {
        ssize_t n = recv(fd, (unsigned char *)&id + offset, sizeof id - offset, MSG_DONTWAIT);
        if (!n) return -1;
        if (n < 0) {
            if (errno != EINTR && errno != EAGAIN && errno != EWOULDBLOCK) return -1;
            if (!lx_pool_wait(fd, POLLIN, until)) return -1;
        } else offset += (size_t)n;
    }
    return id > 0 ? id : -1;
}

static long display_request(struct object *o, int key, int bind_name, const char *path) {
    if (requests < 3 || session_pid <= 0 || !(services & SESSION_WAYLAND)) return -2;
    int pair[2], rc = pair_create(pair);
    if (rc) return rc;
    int32_t request[] = {getpid(), bind_name ? 32 : 64, key};
    if (!desktop_rights(requests, request, sizeof request, pair[1], -1)) {
        close_pair(pair);
        return -111;
    }
    if (bind_name) {
        int ready = lx_pool_reply(pair[0], 'B', NULL);
        close(pair[1]);
        if (!ready) {
            close(pair[0]);
            return -98;
        }
        o->handle = pair[0];
        o->display_listener = 1;
    } else {
        int pid = lx_pool_reply(pair[0], 'X', NULL) ? display_identity(pair[0]) : -1;
        close(pair[1]);
        if (pid < 0) {
            close(pair[0]);
            return -111;
        }
        o->peer_pid = pid;
        o->handle = pair[0];
        o->kind = PEER;
        o->display_client = 1;
    }
    char *address = bind_name ? o->address : o->peer;
    if (key >= 16) {
        *address++ = '@';
        ++path;
    }
    memcpy(address, path, strlen(path) + 1);
    refresh(o, IN | OUT | HUP);
    return 0;
}
#endif

static long local_bind_or_connect(const word *r, thread_range valid, struct object *o) {
    struct unix_name name = {0};
    if (o->kind != UNBOUND || o->node) return -22;
    if (r[2] <= 2 || r[2] > sizeof name) return -22;
    if (!valid(r[1], r[2], 0)) return -14;
    memcpy(&name, (void *)r[1], r[2]);
    if (name.family != 1) return -97;
    int lock_file, bind_name = r[8] == 200;
    if (!memchr(name.path, 0, sizeof name.path)) return -36;
#ifdef LINXNU_DESKTOP_COMMANDS
    if (o->display_listener) return -22;
    int key = display_key(name.path, r[2] - 2);
    if (key >= 0) return display_request(o, key, bind_name, name.path);
    if (!bind_name && !strcmp(name.path, "/tmp/linxnu-bus")) return command_peer(o, name.path, SESSION_BUS);
    if (!bind_name && !strcmp(name.path, "/tmp/linxnu-niri")) return command_peer(o, name.path, SESSION_NIRI);
    char display[64];
    snprintf(display, sizeof display, "/run/user/%d/linxnu-wayland", peer_uid);
    if (!bind_name && (!strcmp(name.path, display) || !strcmp(name.path, "/tmp/linxnu-wayland")))
        return command_peer(o, name.path, SESSION_WAYLAND);
#endif
#if defined(LINXNU_QT) || defined(LINXNU_BUS)
    if (!bind_name && !strcmp(name.path, "/tmp/linxnu-bus")) return imported_peer(o, STREAM_BUS, name.path);
#endif
#ifdef LINXNU_QT
    if (!bind_name && !strcmp(name.path, "/tmp/linxnu-niri")) return imported_peer(o, STREAM_NIRI, name.path);
    if (!bind_name && !strcmp(name.path, "/tmp/linxnu-actions")) return imported_peer(o, STREAM_ACTIONS, name.path);
    if (!bind_name && !strcmp(name.path, "/tmp/linxnu-apps")) return imported_peer(o, STREAM_APPS, name.path);
#if defined(LINXNU_POND) && defined(LINXNU_QT_ROOT) && defined(LINXNU_QT_EGL)
    if (!bind_name && !strcmp(name.path, "/tmp/linxnu-preferences")) return imported_peer(o, STREAM_PREFERENCES, name.path);
    if (!bind_name && !strcmp(name.path, "/tmp/linxnu-files")) return imported_peer(o, STREAM_FILES, name.path);
#endif
    if (!bind_name && !strcmp(name.path, "/tmp/linxnu-shell")) return imported_peer(o, STREAM_SHELL, name.path);
#endif
    enum desktop_endpoint endpoint = classify(name.path, &lock_file);
    if (!endpoint || lock_file) return bind_name ? -13 : -2;
    pthread_mutex_lock(&local_lock);
    struct node *n = find_node(name.path);
    long rc = 0;
    if (bind_name) {
        if (n) rc = -98;
        else if (!(n = add_node(name.path, endpoint, 0))) rc = -28;
        else {
            o->node = n;
            ++n->refs;
            memcpy(o->address, name.path, sizeof o->address);
        }
    } else if (!n) rc = -2;
    else {
        int client = queue_client(n, 0);
        if (client < 0) rc = client;
        else {
            o->handle = client;
            o->kind = PEER;
            memcpy(o->peer, name.path, sizeof o->peer);
        }
    }
    pthread_mutex_unlock(&local_lock);
    if (!rc) refresh(o, IN | OUT | HUP);
    return rc;
}

static long listen_local(const word *r, struct object *o) {
    if (o->kind != UNBOUND && o->kind != LISTENER) return -22;
    int limit = (int)r[1];
    if (limit < 0 || limit > BACKLOG) limit = BACKLOG;
    if (!limit) limit = 1;
#ifdef LINXNU_DESKTOP_COMMANDS
    if (o->display_listener) {
        if (o->kind == LISTENER) return 0;
        if (!lx_pool_tag(o->handle, (unsigned char)limit, -1)) return -5;
        o->kind = LISTENER;
        refresh(o, IN);
        return 0;
    }
#endif
    if (!o->node) return -22;
    int pair[2] = {-1, -1};
    if (o->kind != LISTENER) {
        if (pipe(pair)) return failure(errno);
        if (configure(pair[0]) || configure(pair[1])) {
            close_pair(pair);
            return -5;
        }
    }
    pthread_mutex_lock(&local_lock);
    if (o->kind != LISTENER) {
        o->kind = LISTENER;
        o->handle = pair[0];
        o->node->writer = pair[1];
    }
    o->node->limit = limit;
    pthread_cond_broadcast(&local_change);
    pthread_mutex_unlock(&local_lock);
    refresh(o, IN);
    return 0;
}

static long address_output(thread_range valid, word data, word pointer, const char *path, int copy) {
    if (!valid(pointer, 4, 0) || !valid(pointer, 4, 1)) return -14;
    uint32_t length;
    memcpy(&length, (void *)pointer, 4);
    if (length > INT_MAX) return -22;
    uint32_t full = *path ? (uint32_t)strlen(path) + 3 - (*path == '@') : 2;
    if (length > full) length = full;
    if (length && !valid(data, length, 1)) return -14;
    if (copy) {
        struct unix_name address = {.family = 1};
        if (*path) memcpy(address.path, path, full - 2);
        if (*path == '@') address.path[0] = 0;
        if (length) memcpy((void *)data, &address, length);
        memcpy((void *)pointer, &full, 4);
    }
    return 0;
}

static long accept_local(const word *r, thread_range valid, int fd, struct object *o) {
    if (o->kind != LISTENER) return -22;
    int flags = r[8] == 242 ? (int)r[3] : 0;
    if (flags & ~(CE | NB)) return -22;
    word token = slots[fd - FIRST].generation;
    for (;;) {
        if (slots[fd - FIRST].generation != token) return -9;
        if (r[1]) {
            long rc = address_output(valid, r[1], r[2], "", 0);
            if (rc) return rc;
        }
#ifdef LINXNU_DESKTOP_COMMANDS
        if (o->display_listener) {
            struct survey s = {.until = UINT64_MAX, .count = 1};
            s.fds[0] = (struct pollfd){o->handle, POLLIN, 0};
            int rc = poll(s.fds, 1, 0);
            if (rc < 0) return failure(errno);
            if (!rc) {
                if (o->flags & NB) return -11;
                signal_pending();
                rc = wait_survey(&s);
                if (rc) return rc;
                continue;
            }
            int stream = receive_command_peer(o->handle, 'X');
            int pid = display_identity(o->handle);
            refresh(o, IN);
            if (!lx_pool_tag(o->handle, 'A', -1) || pid < 0 || stream < 0) {
                if (stream >= 0) close(stream);
                return -103;
            }
            int accepted = make_local(PEER, flags, stream);
            if (accepted < 0) {
                close(stream);
                return accepted;
            }
            struct object *peer = lookup(accepted);
            memcpy(peer->address, o->address, sizeof peer->address);
            peer->peer_pid = pid;
            peer->passcred = o->passcred;
            long result = r[1] ? address_output(valid, r[1], r[2], "", 1) : 0;
            int32_t server = getpid();
            if (!result && (!lx_pool_tag(stream, 'X', -1) || !lx_pool_send(stream, &server, sizeof server, -1)))
                result = -103;
            if (result) release(accepted);
            return result ? result : accepted;
        }
#endif
        pthread_mutex_lock(&local_lock);
        struct node *n = o->node;
        if (n->count) {
            struct queued_client q = n->queued[0];
            int accepted = make_local(PEER, flags, q.handle);
            if (accepted < 0) {
                pthread_mutex_unlock(&local_lock);
                return accepted;
            }
            unsigned char byte;
            ssize_t consumed;
            do consumed = read(o->handle, &byte, 1); while (consumed < 0 && errno == EINTR);
            --n->count;
            memmove(n->queued, n->queued + 1, n->count * sizeof *n->queued);
            int empty = !n->count;
            pthread_cond_broadcast(&local_change);
            pthread_mutex_unlock(&local_lock);
            if (empty) refresh(o, IN);
            struct object *peer = lookup(accepted);
            memcpy(peer->address, o->address, sizeof peer->address);
            peer->client = q.client;
            peer->peer_pid = q.pid;
            peer->passcred = o->passcred;
            long rc = r[1] ? address_output(valid, r[1], r[2], "", 1) : 0;
            if (rc || consumed != 1) {
                release(accepted);
                return rc ? rc : -5;
            }
            return accepted;
        }
        pthread_mutex_unlock(&local_lock);
        if (o->flags & NB) return -11;
        signal_pending();
        struct survey s = {.until = UINT64_MAX, .count = 1};
        s.fds[0] = (struct pollfd){o->handle, POLLIN, 0};
        int rc = wait_survey(&s);
        if (rc) return rc;
    }
}

static long socket_options(const word *r, thread_range valid, struct object *o) {
    if (r[1] != 1) return -92;
    int option = (int)r[2];
    if (r[8] == 208) {
        if (option != 2 && option != 16) return -92;
        if (r[4] < 4) return -22;
        if (!valid(r[3], 4, 0)) return -14;
        int value;
        memcpy(&value, (void *)r[3], 4);
        if (option == 2) o->reuseaddr = !!value;
        else o->passcred = !!value;
        return 0;
    }
    if (!valid(r[4], 4, 0) || !valid(r[4], 4, 1)) return -14;
    uint32_t n;
    memcpy(&n, (void *)r[4], 4);
    if (n > INT_MAX) return -22;
    int answer[3] = {0};
    uint32_t length = 4;
    switch (option) {
    case 2: answer[0] = o->reuseaddr; break;
    case 3: case 39: answer[0] = 1; break;
    case 4: case 38: break;
    case 16: answer[0] = o->passcred; break;
    case 17:
        if (o->kind != PEER && o->kind != DISPLAY) return -107;
        answer[0] = o->peer_pid ? o->peer_pid : getpid();
        answer[1] = peer_uid;
        answer[2] = peer_gid;
        length = 12;
        break;
    case 30: answer[0] = o->kind == LISTENER; break;
    default: return -92;
    }
    if (n > length) n = length;
    if (n && !valid(r[3], n, 1)) return -14;
    if (n) memcpy((void *)r[3], answer, n);
    memcpy((void *)r[4], &n, 4);
    return 0;
}

static long local_call(const word *r, thread_range valid, int fd, struct object *o) {
    if (!local_socket(o)) return -88;
#ifdef LINXNU_DESKTOP_COMMANDS
    if (o->resolver) return name_call(r, valid, fd, o);
    if (o->domain && r[8] != 206 && r[8] != 207 && r[8] != 210) return tcp_call(r, valid, fd, o);
#endif
    switch (r[8]) {
    case 200: case 203: return local_bind_or_connect(r, valid, o);
    case 201: return listen_local(r, o);
    case 202: case 242: return accept_local(r, valid, fd, o);
    case 204: return address_output(valid, r[1], r[2], o->address, 1);
    case 205:
        if (o->kind != PEER && o->kind != DISPLAY) return -107;
        return address_output(valid, r[1], r[2], o->peer, 1);
    case 206: case 207: return io_wait(r, valid, fd, o);
    case 208: case 209: return socket_options(r, valid, o);
    case 210: {
        if (o->kind != PEER && o->kind != DISPLAY) return -107;
        if (r[1] > 2) return -22;
        int how = r[1] == 0 ? SHUT_RD : r[1] == 1 ? SHUT_WR : SHUT_RDWR;
        if (shutdown(o->handle, how)) return failure(errno);
        refresh(o, IN | OUT | RDHUP | HUP);
        return 0;
    }
    default: return -38;
    }
}
